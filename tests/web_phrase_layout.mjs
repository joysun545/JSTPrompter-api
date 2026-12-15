import assert from 'node:assert/strict';
import {layoutDisplayRows as layout, displayLetters} from '../web/row-layout.js';
import {splitCues} from '../web/prompter.js';

const legacy = (text,options={}) => layout([text],{...options,phraseLayout:false});
const measureText = t => Array.from(t).reduce((n,c)=>n+(c.codePointAt(0)<128 ? 6 : 10),0);
const cases = [
  ['本周采购的', '300台设备。'],
  ['本周采购的', '３００台设备。'],
  ['本周采购的', '3.14吨物料。'],
  ['请核对数量', '2,000台设备。'],
  ['客户可能要处理', '两种故障。'],
  ['今后准备采购', '二十件配件。'],
  ['今天总共回收', '300台设备需要处理'],
  ['销售部上个月', '卖出了20台设备。'],
  ['公司昨天通知', '销售了20台。'],
  ['客服通知用户并', '换新故障设备。'],
  ['厂商通知调整', '生产计划后再发布。'],
  ['系统需要重新确认', '生产批次以及交付日期。']
];
for (const [left,right] of cases) {
  const text=left+right;
  assert.deepEqual(splitCues(text),[left,right]);
  assert.notDeepEqual(legacy(text).lines,[left,right]);
  const r=layout(Object.freeze([left,right]));
  assert.deepEqual(r.lines,[left,right]);
  const event=r.rebalanceEvents.at(-1);
  assert.equal(event.reason,'whole_phrase_balance');
  assert.deepEqual(event.after,r.lines.map(displayLetters));
}

// Preserve all hard stops, crossed lexical boundaries and protected units.
for (const text of ['工作人员检查开发出口设备。','供应商回收货物需要三天时间。',
                    '以后需要核查采购入库货物。','请确认编号JS-200套装到货。',
                    '销售部昨天卖，出了新产品。','设备需在ABCD-12345678-XZ机房交接。']) {
  assert.deepEqual(layout([text]),legacy(text));
}
const split=['本周采购的300','台设备。'];
assert.deepEqual(splitCues(split.join('\n')),split);
assert.deepEqual(layout([split.join('')],{hardBreakOffsets:[8]}).lines,split);
assert.deepEqual(splitCues('销售部上个月卖\n出了20台设备。'),['销售部上个月卖','出了20台设备。']);

let checks=0;
const texts=[...cases.map(parts=>parts.join('')),
  '😀本周采购的300台设备。“售后服务”涉及新旧零部件。',
  '请核实电机JS-TP-2026-A的交接与付款记录。',
  '上周寄出的2,000件零部件到货后先核对生产批次再通知仓库。',
  '昨天采购了3.25吨物料和二十套设备。'];
for (const text of texts) {
  const chars=Array.from(text);
  for (const maxChars of [1,3,5,7,8,10]) for (const maxWidth of [27,45,52,66,100,Infinity]) {
    const options={maxChars,maxWidth,measureText};
    const base=legacy(text,options), r=layout([text],options);
    assert.equal(r.lines.join(''),text);
    assert.equal(r.lines.length,base.lines.length);
    assert.deepEqual(r.wordSpans,base.wordSpans);
    assert.deepEqual(r.wordBoundaryBreaks,base.wordBoundaryBreaks);
    assert.deepEqual(r.wholeWordOverflowRows,base.wholeWordOverflowRows);
    for (const [i,line] of r.lines.entries()) {
      assert.equal(chars.slice(r.rawStarts[i],r.rawEnds[i]).join(''),line);
      assert.ok(base.wordBoundaryBreaks.includes(r.rawEnds[i]));
      if (displayLetters(line)>maxChars || measureText(line)>maxWidth)
        assert.equal(base.lines[i],line);
    }
    checks++;
  }
}

// Invalid width and dictionary fallback retain the previous algorithm.
const sample=cases[0].join('');
const brokenMeasure = {maxWidth:80,measureText:()=>NaN};
assert.deepEqual(layout([sample],brokenMeasure),legacy(sample,brokenMeasure));
const original=Intl.Segmenter;
try {
  Intl.Segmenter=undefined;
  for (const text of texts) {
    const result=layout([text]);
    assert.ok(result.wordBoundaryDegraded);
    assert.deepEqual(result,legacy(text));
  }
} finally { Intl.Segmenter=original; }

// The page-level rollback takes effect on the next module load only.
globalThis.location={search:'?test=1&phraseLayout=0'};
try {
  const off=await import('../web/row-layout.js?rollback');
  assert.deepEqual(off.layoutDisplayRows([sample]),legacy(sample));
  assert.deepEqual(off.layoutDisplayRows([sample],{phraseLayout:true}),layout([sample]));
} finally { delete globalThis.location; }
console.log('PASS quantity and compound phrase boundaries, '+checks+' responsive checks, fallback and rollback');
