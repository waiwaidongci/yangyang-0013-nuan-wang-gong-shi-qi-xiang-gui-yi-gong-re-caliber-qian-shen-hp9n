import {h} from '/base.js';

export function plantMeters(rows) {
  return `<ul class="meter-register">${rows.map(row=>`<li><strong>${h(row.serial)}</strong><span>${h(row.zone_name)}</span>
    <span>表盘上界 ${row.dial_limit} · 倍率 ${row.multiplier}</span></li>`).join('')}</ul>`;
}

export function chainedReads(rows) {
  return `<table class="meter-flow"><thead><tr><th>日结</th><th>表底衔接</th><th>折算热量</th><th>依据</th></tr></thead>
  <tbody>${rows.map(row=>`<tr><th>${h(row.day)}</th><td>${row.before_reading} → ${row.after_reading}${row.rollover?'（清零）':''}</td>
    <td>${row.amount} MWh</td><td>${h(row.source_ref)} · 日账 v${row.revision}</td></tr>`).join('')}</tbody></table>`;
}

function rolloverText(flag) {
  return flag ? '已核实回零' : '未回零';
}

export function correctionLedger(rows) {
  if (!rows.length) return '<p>尚无交班表底勘误凭证。</p>';
  return `<table class="meter-flow"><thead><tr><th>勘误日期</th><th>更正前表底 / 版本</th><th>更正后表底 / 版本</th><th>重算热量与凭证</th></tr></thead>
  <tbody>${rows.map(row=>`<tr>
    <th>${h(row.first_day)} → ${h(row.second_day)}<br><small>${h(row.serial)} · ${h(row.zone_name)}</small></th>
    <td>${h(row.first_day)} ${row.first_before_reading}→${row.first_after_reading}（${rolloverText(row.first_rollover)}）v${row.first_old_revision}<br>
        ${h(row.second_day)} ${row.second_before_reading}→${row.second_after_reading}（${rolloverText(row.second_rollover)}）v${row.second_old_revision}</td>
    <td>${h(row.first_day)} ${row.corrected_first_before}→${row.corrected_first_after}（${rolloverText(row.corrected_first_rollover)}）v${row.first_new_revision}<br>
        ${h(row.second_day)} ${row.corrected_second_before}→${row.corrected_second_after}（${rolloverText(row.corrected_second_rollover)}）v${row.second_new_revision}</td>
    <td>${row.first_new_mwh} / ${row.second_new_mwh} MWh<br><small>${h(row.reason)}</small></td>
  </tr>`).join('')}</tbody></table>`;
}
