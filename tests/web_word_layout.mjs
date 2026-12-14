import assert from 'node:assert/strict';
import {layoutDisplayRows as layout, displayLetters} from '../web/row-layout.js';

// Exercise the actual public layout function. Vary both responsive limits
// independently and check original scalar offsets, including a surrogate pair.
let count = 0;
const measureText = t => Array.from(t).reduce((n,c) => n+(c.codePointAt(0)<128 ? 6 : 10),0);
const scenarios = [
  ['记录设备身份和收货组织。','收货'],
  ['可以追溯问题零部件的来源。','零部件'],
  ['包装箱抵达码头后收货完成。','收货'],
  ['应当另行通知零部件采购员。','零部件'],
  ['😀厂家发货，客户收货。','发货','收货'],
  ['仓库退货换货验货备货进货补货。','退货','换货','验货','备货','进货','补货'],
  ['输入1,200和3.14。','1,200','3.14'],
  ['设备ABCD-12345678-XZ已入库。','ABCD-12345678-XZ'],
];
for (const [text,...terms] of scenarios) {
  for (const maxChars of [1,3,5,7,8,9,10]) for (const maxWidth of [24,47,70,99,160,Infinity]) {
    const r=layout([text],{maxChars,maxWidth,measureText});
    assert.equal(r.lines.join(''),text);
    for (const term of terms) assert.ok(r.lines.some(row => row.includes(term)),text+' '+r.lines.join('/'));
    r.lines.forEach((line,i) => {
      assert.equal(Array.from(text).slice(r.rawStarts[i],r.rawEnds[i]).join(''),line);
      if (displayLetters(line)>maxChars || measureText(line)>maxWidth)
        assert.ok(r.wholeWordOverflowRows.some(w=>w.line_index===i && w.word_count===1));
    });
    count++;
  }
}
for (const [left,right] of [['回收','货物'],['代收','货款'],['查收','货品'],['验收','货物'],
                           ['开发','货运'],['回收','货架'],['收','货款'],['一零','部件'],['重发','货品'],['查验','货品'],['签收','货品']]) {
  const result=layout([left+right],{maxChars:2});
  assert.ok(result.wordBoundaryBreaks.includes(Array.from(left).length),left+' / '+right);
  assert.ok(result.rawEnds.includes(Array.from(left).length));
}
for (const [head,tail] of [
  ['我们检查','关键零部件的精度。'],['应该了解','主要零配件的情况。'],
  ['应当了解','新型紧固件的用途。'],['我们更换','通用易损件的包装。']
]) {
  assert.deepEqual(layout([head+tail]).lines,[head,tail]);
  const narrow=layout([head+tail],{maxChars:6});
  assert.ok(narrow.lines.every(line=>displayLetters(line)<=6));
}
assert.deepEqual(layout(['我们需要立即核查关键控制器的来源。']).lines,
  ['我们需要立即核查关键','控制器的来源。']);
assert.deepEqual(layout(['需要再次确认核心控制器的技术参数。']).lines,
  ['需要再次确认核心','控制器的技术参数。']);
assert.deepEqual(layout(['收，货。']).lines,['收，','货。']);
assert.deepEqual(layout(['收货'],{hardBreakOffsets:[1]}).lines,['收','货']);
const input=Object.freeze(['记录设备身份和收','货组织。']);
assert.ok(layout(input).lines.some(row=>row.includes('收货')));
const original=Intl.Segmenter;
try {
  Intl.Segmenter=undefined;
  for (const text of ['回收货物','零部件','收货']) {
    const r=layout([text],{maxChars:1});
    assert.equal(r.wordBoundaryDegraded,true);
    assert.deepEqual(r.lines,[text]);
  }
} finally { Intl.Segmenter=original; }
console.log('PASS compound boundaries, '+count+' responsive cases, overlap, punctuation, paragraph and fallback');
