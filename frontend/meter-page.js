import {api,h} from '/base.js';
import {chainedReads,correctionLedger,plantMeters} from './meter-register.js';

function correctionKey() {
  const random = crypto.getRandomValues(new Uint8Array(6))
    .reduce((acc, byte) => acc + byte.toString(16).padStart(2, '0'), '');
  return `CORR-${new Date().toISOString().slice(0, 10).replaceAll('-', '')}-${random}`;
}

function latestByDay(reads) {
  const map = new Map();
  for (const row of reads) if (!map.has(row.day)) map.set(row.day, row);
  return map;
}

export async function meterPage(outlet,base,all,period,role,redraw,ui) {
  const [meter,book,correctionBook]=await Promise.all([
    api(base+'/meters'),api(base+'/worksheet'),api(base+'/meters/corrections')]);
  const canWrite=role==='operator' && !book.notice;
  const existing=new Set(meter.meters.map(row=>row.zone_id));
  const candidates=book.zones.filter(row=>!existing.has(row.id));
  outlet.innerHTML=ui.intro('累计表底','核对相邻日首尾表底，识别回零并折算为日供热量。源账保留表号和录入凭证。',all,period)
    +`<div class="meter-desk"><section class="heat-sheet"><h2>账期计量表</h2>
    ${meter.meters.length?plantMeters(meter.meters):'<p>演示日账可继续手工查阅。登记累计表后，由表底差换算新的热量版本。</p>'}
    <h3>表底换算流水</h3><div class="meter-scroll">${meter.reads.length?chainedReads(meter.reads):'<p>尚无累计读数。</p>'}</div>
    <h3>交班表底勘误凭证</h3><div class="meter-scroll">${correctionLedger(correctionBook.corrections)}</div>
    </section>
    <aside class="register-sheet"><h2>计量登记</h2>${canWrite && candidates.length?`<form id="meter-create">
    <label>片区<select name="zone_id">${candidates.map(row=>`<option value="${row.id}">${h(row.zone_name)}</option>`).join('')}</select></label>
    <label>计量表序列号<input name="serial" minlength="3" required></label>
    <div class="field-pair"><label>表盘上界<input name="dial_limit" type="number" min="1" step="0.001" required></label>
    <label>倍率<input name="multiplier" type="number" value="1" min=".001" step=".001" required></label></div>
    <button type="submit">注册累计计量表</button></form>`:''}
    ${canWrite && meter.meters.length?`<form id="meter-read">
    <label>计量表<select name="meter">${meter.meters.map(row=>`<option value="${row.id}">${h(row.serial)} · ${h(row.zone_name)}</option>`).join('')}</select></label>
    <label>日结日<input name="day" type="date" min="${h(period.starts_on)}" max="${h(period.ends_on)}" required></label>
    <div class="field-pair"><label>首数<input name="before_reading" type="number" min="0" step=".001" required></label>
    <label>尾数<input name="after_reading" type="number" min="0" step=".001" required></label></div>
    <label>表盘是否回零<select name="rollover"><option value="no">未回零</option><option value="yes">已核实回零</option></select></label>
    <label>日结原始凭证<input name="source_ref" minlength="4" required></label><button type="submit">审查衔接并生成日账</button></form>`:''}
    ${canWrite && meter.meters.length && meter.reads.length>=2?`<form id="meter-correction">
    <h3>两日联合勘误（昨日尾数 + 今日首数）</h3>
    <label>计量表<select name="meter">${meter.meters.map(row=>`<option value="${row.id}">${h(row.serial)} · ${h(row.zone_name)}</option>`).join('')}</select></label>
    <div class="field-pair"><label>昨日（勘误日一）<input name="first_day" type="date" min="${h(period.starts_on)}" max="${h(period.ends_on)}" required></label>
    <label>今日（勘误日二）<input name="second_day" type="date" min="${h(period.starts_on)}" max="${h(period.ends_on)}" required></label></div>
    <div class="field-pair"><label>昨日当前版本<input name="expected_first_revision" type="number" min="1" required readonly></label>
    <label>今日当前版本<input name="expected_second_revision" type="number" min="1" required readonly></label></div>
    <fieldset><legend>昨日更正表底</legend>
    <div class="field-pair"><label>首数<input name="first_before" type="number" min="0" step=".001" required></label>
    <label>尾数<input name="first_after" type="number" min="0" step=".001" required></label></div>
    <label>昨日表盘是否回零<select name="first_rollover"><option value="no">未回零</option><option value="yes">已核实回零</option></select></label></fieldset>
    <fieldset><legend>今日更正表底</legend>
    <div class="field-pair"><label>首数<input name="second_before" type="number" min="0" step=".001" required></label>
    <label>尾数<input name="second_after" type="number" min="0" step=".001" required></label></div>
    <label>今日表盘是否回零<select name="second_rollover"><option value="no">未回零</option><option value="yes">已核实回零</option></select></label></fieldset>
    <label>勘误原因<input name="reason" minlength="4" required placeholder="交班表底抄错，两日联合重算"></label>
    <label>勘误凭证编号/账页<input name="source_ref" minlength="4" required placeholder="shift-handover-1123.pdf"></label>
    <input type="hidden" name="idempotency_key" value="${correctionKey()}">
    <button type="submit">联合重算并勘误入账</button>
    <p class="hint">任一天校验不过则两日均不入账；提交期间任一天被改动将退回重核。</p></form>`:''}
    ${!canWrite?'<p>现有累计表底及其折算日账均可追溯。已签审账期冻结。</p>':''}
    <p role="status" data-feedback></p></aside></div>`;
  ui.bind(outlet,'#meter-create',form=>{
    const data=Object.fromEntries(form);
    return api(base+'/meters','POST',{...data,zone_id:Number(data.zone_id)});
  },redraw);
  ui.bind(outlet,'#meter-read',form=>{
    const {meter,...data}=Object.fromEntries(form);
    return api(base+'/meters/'+meter+'/read','POST',{...data,rollover:data.rollover==='yes'});
  },redraw);

  const correctionForm=outlet.querySelector('#meter-correction');
  if (correctionForm) {
    const readsByDay=latestByDay(meter.reads);
    const fill=()=>{
      const meterId=correctionForm.elements.meter.value;
      const first=readsByDay.get(correctionForm.elements.first_day.value);
      const second=readsByDay.get(correctionForm.elements.second_day.value);
      const owned=row=>row && String(row.meter_id)===String(meterId);
      correctionForm.elements.expected_first_revision.value=owned(first)?first.revision:'';
      correctionForm.elements.expected_second_revision.value=owned(second)?second.revision:'';
      if (owned(first)) {
        correctionForm.elements.first_before.value=first.before_reading;
        correctionForm.elements.first_after.value=first.after_reading;
        correctionForm.elements.first_rollover.value=first.rollover?'yes':'no';
      }
      if (owned(second)) {
        correctionForm.elements.second_before.value=second.before_reading;
        correctionForm.elements.second_after.value=second.after_reading;
        correctionForm.elements.second_rollover.value=second.rollover?'yes':'no';
      }
    };
    ['meter','first_day','second_day'].forEach(name=>
      correctionForm.elements[name].addEventListener('change',fill));
    fill();
    ui.bind(outlet,'#meter-correction',form=>{
      const data=Object.fromEntries(form);
      return api(base+'/meters/'+data.meter+'/corrections','POST',{
        first_day:data.first_day,second_day:data.second_day,
        expected_first_revision:Number(data.expected_first_revision),
        expected_second_revision:Number(data.expected_second_revision),
        first_reading:{before_reading:Number(data.first_before),after_reading:Number(data.first_after),
          rollover:data.first_rollover==='yes'},
        second_reading:{before_reading:Number(data.second_before),after_reading:Number(data.second_after),
          rollover:data.second_rollover==='yes'},
        idempotency_key:data.idempotency_key,reason:data.reason,source_ref:data.source_ref,
      });
    },redraw);
  }
}
