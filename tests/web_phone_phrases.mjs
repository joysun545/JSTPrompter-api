// Phone phrase balance operates only on measured P7 rows, without changing
// the word spans shared with older sessions and desktops.
import assert from 'node:assert/strict';
import {displayLetters,layoutDisplayRows as layout} from '../web/row-layout.js';
import {layoutPhoneRows as phone} from '../web/phone-phrases.js';

const measureText = text => Array.from(text).reduce((n,c) => n+(/\p{ASCII}/u.test(c)?17:30),0);
const opts = {maxWidth:319,measureText};
const segments = [
  ['等待却可能花上', '几个小时。'],
  ['这是产品组团队', '开发的新程序。'],
  ['仔细对齐字幕', '与口播节奏。'],
  ['关键的关键词','提炼技术。'],
  ['客户累计需要','20多台设备。'],
  ['近期客户需要','几百台设备。'],
  ['目前车间需要','几十台设备。'],
  ['多个工位需要','几台设备才能生产。'],
  ['一些普通人依靠','一键成片技术。'],
];
const Native = Intl.Segmenter;
// Keep the phone test dictionary independent of the installed ICU version.
// The Intl grapheme engine and P7 numeric/model ranges remain active.
class Reduced extends Native {
  segment(text) {
    if (this.resolvedOptions().granularity!=='word') return super.segment(text);
    const dictionary = /等待|可能|花上|小时|产品|团队|程序|仔细|对齐|字幕|节奏|关键|提炼|技术|客户|累计|需要|多台|设备|近期|几百|目前|车间|十台|多个|才能|生产|一些|普通|依靠|[A-Za-z0-9]+|./gu;
    return Array.from(text.matchAll(dictionary),m=>({
      segment:m[0],index:m.index,isWordLike:/[\p{L}\p{N}]/u.test(m[0])
    }));
  }
}
let checks=0;
try {
  Intl.Segmenter=Reduced;
  for (const expected of segments) {
    const text=expected.join(''), base=layout([text],opts), result=phone([text],opts);
    assert.deepEqual(result.lines,expected);
    assert.notDeepEqual(base.lines,result.lines);
    assert.deepEqual(phone(Object.freeze(base.lines),opts),result);
    assert.equal(result.rebalanceEvents.at(-1).reason,'phone_phrase_balance');
    assert.deepEqual(phone([text],{...opts,hardBreakOffsets:base.rawEnds}).lines,base.lines);
    assert.deepEqual(phone([text],{...opts,phraseLayout:false}),
      layout([text],{...opts,phraseLayout:false}));
    assert.deepEqual(phone([text]),layout([text]));
    assert.deepEqual(phone([text],{...opts,measureText:()=>NaN}),layout([text],{...opts,measureText:()=>NaN}));
  }

  class Small extends Native {
    segment(text) {
      const output=super.segment(text);
      if (this.resolvedOptions().granularity!=='word') return output;
      return Array.from(output).flatMap(x=>/^[\u4e00-\u9fa5]+$/u.test(x.segment)
        ? Array.from(x.segment,(segment,i)=>({...x,index:x.index+i,segment})) : x);
    }
  }
  Intl.Segmenter=Small;
  for (const text of ['现在需要切换窗口播放讲解视频。','每位员工都需要开发票才能交款。',
                      '订单审批通过须开发货单。','通信端口播放讲解视频。','需要先打开门口播放设备。',
                      '校对字幕与口，播节奏。','你也可以选择几个，小时过后送达。'])
    assert.deepEqual(phone([text],opts),layout([text],opts));

  const examples=[...segments.map(row=>row.join('')),
    '总共需要二十多个小时。','花费了多少个月时间？','用户大约有多少台设备需要召回？',
    '😀不到3.14个小时就可以入库。','本期需要采购２，０００台设备。','“这次采购需要几个月？”',
    '请在JS-TP-2026-A号机房播放。','收到订单后要核查几批零部件的数量。',
    '销售部上个月卖出了20台设备。','上年多次采购，金额达12,345.75元。'];
  for (const Dictionary of [Native,Reduced,Small]) {
    Intl.Segmenter=Dictionary;
    for (const text of examples) {
      const chars=Array.from(text);
      for (const maxChars of [1,3,5,7,8,10]) for (const maxWidth of [85,137,200,260,300,319,390]) {
        const page={maxChars,maxWidth,measureText};
        const base=layout([text],page), r=phone([text],page);
        assert.equal(r.lines.length,base.lines.length);
        assert.equal(r.lines.join(''),text);
        for(const key of ['wordSpans','wordBoundaryBreaks','wholeWordOverflowRows','needsFit'])
          assert.deepEqual(r[key],base[key]);
        r.lines.forEach((line,i)=>{
          assert.equal(chars.slice(r.rawStarts[i],r.rawEnds[i]).join(''),line);
          assert.ok(base.wordBoundaryBreaks.includes(r.rawEnds[i]));
          if(line===base.lines[i])return;
          assert.ok(displayLetters(line)>=3&&displayLetters(line)<=maxChars);
          assert.ok(measureText(line)<=maxWidth);
        });
        checks++;
      }
    }
  }
  Intl.Segmenter=undefined;
  for (const text of examples) assert.deepEqual(phone([text],opts),layout([text],opts));
} finally {Intl.Segmenter=Native}
console.log('PASS phone phrase cuts, hard breaks, '+checks+' measured checks, fallback and rollback');

// The default P7 decisions must survive on narrow screens too.
for(const [left,right] of [
  ['这家门店是否已','卖出了125台呢？'],
  ['北京门店本月','销售了40台。'],
  ['车间退回的','150台设备，'],
  ['仓库发货和终端交付','应有独立凭证。'],
  ['近期公司需要修改','生产计划和交货日期。'],
  ['质检小组近日发现','某一批次零配件损坏。'],
  ['维护人员可选择','两种型号。'],
  ['请把订单号与设备','生产批次一起记录。']
]){
  for(const maxWidth of [110,170,240,300,319,375,486]) {
    const page={measureText,maxWidth}, text=left+right;
    assert.deepEqual(phone([text],page),layout([text],page));
  }
}
console.log('PASS phone respects eight P7 reference phrases at seven widths');
