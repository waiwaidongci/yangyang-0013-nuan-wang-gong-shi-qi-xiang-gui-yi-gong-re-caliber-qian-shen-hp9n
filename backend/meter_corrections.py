"""交班表底勘误：一次改昨日尾数和今日首数，两天联合重算、联合入账。

并发约定
--------
冻结试算（heat_book.freeze）与勘误都先取同一把账期级咨询锁，因此一份冻结快照
只会取到更正前或更正后的一整对日账，不会出现一天新版、一天旧版的混合数据。
勘误再用日账版本号做乐观检测：送出时任一天已被别的事务改动，整体退回重核。
"""
from datetime import timedelta

from fastapi import HTTPException

from heat_book import add_entry, period_for, writable_period
from meter_correction_rules import MeterRuleError, validate_correction
from meter_journal import readings

# 与 heat_book.freeze 共用的账期级串行锁，保证“冻结/勘误”互斥
METER_LOCK_KEY = 4711023


def lock_period(cx, period_id):
    period_for(cx, period_id)
    cx.execute("SELECT pg_advisory_xact_lock(%s)", (METER_LOCK_KEY,))


def _meter_for(cx, period_id, meter_id):
    meter = cx.execute(
        """SELECT m.*,z.zone_name FROM zone_meters m JOIN heated_zones z ON z.id=m.zone_id
           WHERE m.id=%s AND z.period_id=%s""",
        (meter_id, period_id),
    ).fetchone()
    if meter is None:
        raise HTTPException(404, "该账期没有此采暖表号")
    return meter


def _latest_journal(cx, meter_id, day):
    """取某日当前生效的表底流水（含关联日账版本），并锁住该行防并发改。"""
    return cx.execute(
        """SELECT j.*,i.amount,i.source_ref,i.revision FROM meter_journal j
           JOIN daily_inputs i ON i.id=j.input_id
           WHERE j.meter_id=%s AND j.day=%s ORDER BY j.id DESC LIMIT 1 FOR UPDATE OF j""",
        (meter_id, day),
    ).fetchone()


def corrections_for(cx, period_id):
    period_for(cx, period_id)
    return cx.execute(
        """SELECT c.*,m.serial,z.zone_name FROM meter_reading_corrections c
           JOIN zone_meters m ON m.id=c.meter_id JOIN heated_zones z ON z.id=m.zone_id
           WHERE z.period_id=%s ORDER BY c.id DESC""",
        (period_id,),
    ).fetchall()


def _receipt(row, replayed=False):
    return {"correction": row,
            "idempotent": replayed,
            "days": [
                {"day": row["first_day"], "revision": row["first_new_revision"], "mwh": row["first_new_mwh"]},
                {"day": row["second_day"], "revision": row["second_new_revision"], "mwh": row["second_new_mwh"]},
            ]}


def submit_correction(cx, period_id, meter_id, body, actor):
    # 1. 账期级互斥锁：与冻结试算串行，快照只能取更正前或更正后的一对日账
    lock_period(cx, period_id)
    writable_period(cx, period_id)
    meter = _meter_for(cx, period_id, meter_id)
    first_day, second_day = body.first_day, body.second_day

    # 2. 幂等：同一勘误（表号 + 客户端令牌）重试不重复记账
    existing = cx.execute(
        "SELECT * FROM meter_reading_corrections WHERE meter_id=%s AND idempotency_key=%s",
        (meter_id, body.idempotency_key),
    ).fetchone()
    if existing:
        if existing["status"] != "posted":
            raise HTTPException(409, "该勘误已退回，请重核后使用新的勘误编号提交")
        return _receipt(existing, replayed=True)

    # 3. 乐观并发：送出时任一天已被改动（版本号变化或流水缺失）即退回重核
    first_old = _latest_journal(cx, meter_id, first_day)
    second_old = _latest_journal(cx, meter_id, second_day)
    if first_old is None or second_old is None:
        raise HTTPException(409, "两日须已有累计表底流水，缺流水的日期先走正常表底录入")
    if first_old["revision"] != body.expected_first_revision:
        raise HTTPException(409, f"{first_day} 日账已被改动（当前 v{first_old['revision']}），勘误退回重核")
    if second_old["revision"] != body.expected_second_revision:
        raise HTTPException(409, f"{second_day} 日账已被改动（当前 v{second_old['revision']}），勘误退回重核")

    # 4. 边界衔接：勘误后还要与更早一天、更晚一天的既有流水对得上
    prior = readings(cx, meter_id, first_day - timedelta(days=1))
    succeeding = readings(cx, meter_id, second_day + timedelta(days=1))
    if prior and body.first_reading.before_reading != prior["after_reading"]:
        raise HTTPException(409, f"{first_day} 首数与前一日尾数不衔接，退回重核")
    if succeeding and body.second_reading.after_reading != succeeding["before_reading"]:
        raise HTTPException(409, f"{second_day} 尾数与次日首数不衔接，退回重核")

    # 5. 纯规则校验并按各自回零情况重算两天热量；任一天过不了即抛错整体回滚
    def rule_shape(reading):
        return {"before": reading.before_reading, "after": reading.after_reading,
                "rollover": reading.rollover}

    try:
        draft = validate_correction(
            meter, first_day, second_day, first_old, second_old,
            rule_shape(body.first_reading), rule_shape(body.second_reading),
        )
    except MeterRuleError as exc:
        raise HTTPException(409, str(exc)) from exc

    # 6. 联合入账：两条新热量版本 + 两条新流水，同一事务，失败则一条都不留
    new_first = add_entry(
        cx, period_id,
        {"zone_id": meter["zone_id"], "day": first_day, "channel": "heat",
         "amount": draft.first.mwh, "source_ref": body.source_ref},
        actor, via_meter=True,
    )
    new_second = add_entry(
        cx, period_id,
        {"zone_id": meter["zone_id"], "day": second_day, "channel": "heat",
         "amount": draft.second.mwh, "source_ref": body.source_ref},
        actor, via_meter=True,
    )
    first_journal = cx.execute(
        """INSERT INTO meter_journal(meter_id,input_id,day,before_reading,after_reading,rollover,previous_journal_id)
           VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
        (meter_id, new_first["id"], first_day, draft.first.before, draft.first.after,
         draft.first.rollover, first_old["id"]),
    ).fetchone()
    second_journal = cx.execute(
        """INSERT INTO meter_journal(meter_id,input_id,day,before_reading,after_reading,rollover,previous_journal_id)
           VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
        (meter_id, new_second["id"], second_day, draft.second.before, draft.second.after,
         draft.second.rollover, second_old["id"]),
    ).fetchone()

    row = cx.execute(
        """INSERT INTO meter_reading_corrections(
             meter_id,first_day,second_day,idempotency_key,reason,
             expected_first_revision,expected_second_revision,
             first_before_reading,first_after_reading,first_rollover,first_old_revision,
             second_before_reading,second_after_reading,second_rollover,second_old_revision,
             corrected_first_before,corrected_first_after,corrected_first_rollover,
             corrected_second_before,corrected_second_after,corrected_second_rollover,
             first_new_journal_id,second_new_journal_id,first_new_revision,second_new_revision,
             first_new_mwh,second_new_mwh,entered_by,posted_at)
           VALUES (%(meter_id)s,%(first_day)s,%(second_day)s,%(idempotency_key)s,%(reason)s,
             %(efr)s,%(esr)s,
             %(fbr)s,%(far)s,%(fro)s,%(forv)s,
             %(sbr)s,%(sar)s,%(sro)s,%(sorv)s,
             %(cfb)s,%(cfa)s,%(cfro)s,%(csb)s,%(csa)s,%(csro)s,
             %(fj)s,%(sj)s,%(fnr)s,%(snr)s,%(fmwh)s,%(smwh)s,%(actor)s,now())
           RETURNING *""",
        {
            "meter_id": meter_id, "first_day": first_day, "second_day": second_day,
            "idempotency_key": body.idempotency_key, "reason": body.reason,
            "efr": body.expected_first_revision, "esr": body.expected_second_revision,
            "fbr": first_old["before_reading"], "far": first_old["after_reading"],
            "fro": first_old["rollover"], "forv": first_old["revision"],
            "sbr": second_old["before_reading"], "sar": second_old["after_reading"],
            "sro": second_old["rollover"], "sorv": second_old["revision"],
            "cfb": draft.first.before, "cfa": draft.first.after, "cfro": draft.first.rollover,
            "csb": draft.second.before, "csa": draft.second.after, "csro": draft.second.rollover,
            "fj": first_journal["id"], "sj": second_journal["id"],
            "fnr": new_first["revision"], "snr": new_second["revision"],
            "fmwh": draft.first.mwh, "smwh": draft.second.mwh, "actor": actor,
        },
    ).fetchone()
    return _receipt(row)