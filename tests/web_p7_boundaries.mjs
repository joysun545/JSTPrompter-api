import assert from 'node:assert/strict';
import {layoutDisplayRows as layout, displayLetters} from '../web/row-layout.js';
import {splitCues} from '../web/prompter.js';

// Synthetic examples of all eight accepted P7 boundary changes. Each pair
// names the intended display rows and the previous cut in Unicode scalars.
const cases = [
  ['这家门店是否已',     '卖出了125台呢？',       8],
  ['北京门店本月',       '销售了40台。',          8],
  ['车间退回的',         '150台设备，',           8],
  ['仓库发货和终端交付', '应有独立凭证。',        7],
  ['近期公司需要修改',   '生产计划和交货日期。', 10],
  ['质检小组近日发现',   '某一批次零配件损坏。', 10],
  ['维护人员可选择',     '两种型号。',            8],
  ['请把订单号与设备',   '生产批次一起记录。',   10],
];
const measureText = text => Array.from(text).reduce((w,ch) => w+(/[0-9]/u.test(ch) ? 17 : 30), 0);
const page = {maxWidth:486, measureText};
const accepted = [], previous = [];
for (const [left,right,cut] of cases) {
  const text = left+right, chars = Array.from(text);
  const old = [chars.slice(0,cut).join(''),chars.slice(cut).join('')];
  const expected = [left,right];
  accepted.push(...expected);
  previous.push(...old);
  // A soft alignment boundary may move. A user-entered newline must win.
  assert.deepEqual(layout([text],{...page,phraseLayout:false}).lines,old);
  assert.deepEqual(layout(Object.freeze(old),page).lines,expected);
  assert.deepEqual(splitCues(old.join('\n'),page),old);
  assert.deepEqual(layout([text],{...page,hardBreakOffsets:[cut]}).lines,old);

  // Exercise the exact room required for both lines, then remove one pixel.
  const minimum = Math.max(...expected.map(measureText));
  assert.deepEqual(splitCues(text,{measureText,maxWidth:minimum}),expected);
  const narrow = {measureText,maxWidth:minimum-1};
  const base = layout([text],{...narrow,phraseLayout:false});
  const r = layout([text],narrow);
  assert.equal(r.lines.join(''),text);
  assert.equal(r.lines.length,base.lines.length);
  assert.deepEqual(r.wordSpans,base.wordSpans);
  assert.ok(r.rawEnds.every(end=>base.wordBoundaryBreaks.includes(end)));
  assert.equal(r.needsFit,false);
  assert.ok(r.lines.every(line=>measureText(line)<=narrow.maxWidth));
}

// Reflow the entire sequence without losing punctuation, old source offsets
// or the direction of the adjustment (one case moves the cut to the right).
const all = accepted.join('');
const result = layout(previous,page);
assert.deepEqual(result.lines,accepted);
assert.deepEqual(splitCues(all,page),accepted);
const events = result.rebalanceEvents.filter(e=>e.reason==='whole_phrase_balance');
assert.deepEqual(events.map(e=>[e.segment,e.before,e.after]),cases.map((pair,i)=>[
  i, previous.slice(2*i,2*i+2).map(displayLetters),pair.slice(0,2).map(displayLetters)
]));
assert.deepEqual(result.rawEnds,accepted.map((_,i)=>Array.from(accepted.slice(0,i+1).join('')).length));
globalThis.location = {search:'?phraseLayout=0'};
try {
  const off = await import('../web/row-layout.js?p7-rollback');
  assert.deepEqual(off.layoutDisplayRows(accepted,page).lines,previous);
  assert.deepEqual(off.layoutDisplayRows(previous,{...page,phraseLayout:true}).lines,accepted);
} finally { delete globalThis.location; }

// On small displays a phrase may land on a different row in a
// three-row passage. Verify the preferred legal cuts for six to eight letters.
for (const [index,maxChars,expected] of [
  [7,6,['请把订单号与','设备生产批次','一起记录。']],
  [3,7,['仓库发货和','终端交付应有','独立凭证。']],
  [0,8,['这家门店是否已','卖出了125台呢？']],
]) {
  const text = cases[index].slice(0,2).join('');
  assert.deepEqual(splitCues(text,{...page,maxChars}),expected);
}

console.log('PASS all eight P7 boundaries, manual breaks, measured widths, narrow rows and rollback');
