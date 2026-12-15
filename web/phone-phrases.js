// A measured phone can move a single existing row cut to either edge of a
// complete phrase. P7 owns the atoms, punctuation and hard boundaries.
import {layoutDisplayRows} from './row-layout.js';

const enabled = typeof location === 'undefined' ||
  new URLSearchParams(location.search).get('phraseLayout') !== '0';
const term = /^(?:开发|口播|录制|剪辑|字幕|分镜|转场|关键词|金句|语义|构图|编导|一键|一键成片)$/u;
const estimate = /(?:几|多少|[几数上][十百千万亿]+|[0-9零〇一二两三四五六七八九十百千万亿]+[几多])/u;
const amount = new RegExp('^'+estimate.source+'(?:[台件套辆个份批组张位家种次吨米元秒天年月日部]|批次|公斤|千克|公里|小时|分钟)$','u');
const duration = new RegExp('^(?:'+estimate.source+'|[0-9零〇一二两三四五六七八九十百千万亿]+)(?:个(?:小时|星期|月|季度)|分钟|小时|秒钟|工作日)$','u');
const noun = /^(?:设备|机组|控制器|零配件|零部件|配件|产品|物料|货物|订单|合同|客户|用户|问题|方案)$/u;
// Ambiguous middle pairs when the mobile dictionary yields single characters.
const overlap = /^(?:窗口|门口|路口|入口|出口|接口|端口|港口|人口|开具|发货|发票|发言|发布|播放|播音|播报|片段|片刻|花上|多少)$/u;

function phraseAt(atoms, cut) {
  const forms = atoms.map(a => a.text.normalize('NFKC').replace(/^[\p{Ps}\p{Pi}"']+|[\p{P}\s]+$/gu,''));
  const cross = i => overlap.test((forms[i-1]?.at(-1)||'')+(forms[i]?.[0]||''));
  let best=null;
  for (let i=Math.max(0,cut-6);i<cut;i++) {
    if (cross(i)) continue;
    let word='';
    for (let j=i;j<atoms.length && j<i+6;j++) {
      if (atoms[j].kinds.includes('model') || (j>i && /\s$/u.test(atoms[j-1].text))) break;
      word+=forms[j];
      if (word.length>16) break;
      if (cross(j+1)) continue;
      const quantity=amount.test(word);
      if (!quantity && !duration.test(word) && !term.test(word)) continue;
      const end=j+1+Number(quantity && noun.test(forms[j+1]) && !/\s$/u.test(atoms[j].text));
      if (cut>=end || cross(end)) continue;
      // Prefer the complete phrase, including a preceding ordinal or
      // conjunction, when that particle was emitted as its own token.
      const start=(forms[i-1]==='第'||forms[i-1]==='与') ? i-1 : i;
      if (cross(start)) continue;
      if (!best || end-start > best[1]-best[0]) best=[start,end];
    }
  }
  return best;
}

export function layoutPhoneRows(alignmentLines,options={}) {
  const base=layoutDisplayRows(alignmentLines,options);
  if (!(options.phraseLayout??enabled) || !base.widthMeasurementEnabled || base.measurementFallback ||
      base.wordBoundaryDegraded || base.lines.length<2) return base;
  const lines=base.lines.slice(),rawEnds=base.rawEnds.slice(),rawStarts=base.rawStarts.slice();
  const rebalanceEvents=base.rebalanceEvents.slice(), hard=new Set(options.hardBreakOffsets);
  const index=new Map(base.wordSpans.map((a,i)=>[a.raw_end,i+1]));
  index.set(0,0);
  const width=text=>{try{return Number(options.measureText(text))}catch{return NaN}};
  for (let row=0;row+1<lines.length;row++) {
    // A punctuation/paragraph boundary can never move. Both immediate
    // neighbours of this cut must be spoken letters.
    if (hard.has(rawEnds[row]) || !/[\p{L}\p{N}]$/u.test(lines[row]) ||
        !/^[\p{L}\p{N}]/u.test(lines[row+1])) continue;
    const start=index.get(rawStarts[row]),cut=index.get(rawEnds[row])-start;
    const atoms=base.wordSpans.slice(start,index.get(rawEnds[row+1]));
    const edges=phraseAt(atoms,cut);
    if (!edges) continue;
    const count=group=>group.reduce((n,a)=>n+a.letter_count,0);
    const before=[count(atoms.slice(0,cut)),count(atoms.slice(cut))];
    let best=null;
    for(const edge of edges) {
      const groups=[atoms.slice(0,edge),atoms.slice(edge)], after=groups.map(count);
      if (Math.min(...after)<3 || Math.max(...after)>base.maxChars) continue;
      const pair=groups.map(g=>g.map(a=>a.text).join(''));
      const widths=pair.map(width);
      if (!widths.every(w=>Number.isFinite(w)&&w>0)) return base;
      if (Math.max(...widths)>base.maxWidth+.01) continue;
      const borrowed=before[0]-after[0],score=Math.abs(after[0]-after[1])+Math.abs(borrowed);
      if (!best || score<best.score) best={edge,pair,after,borrowed,score};
    }
    if (!best) continue;
    [lines[row],lines[row+1]]=best.pair;
    rawEnds[row]=rawStarts[row+1]=atoms[best.edge].raw_start;
    rebalanceEvents.push({row,before,after:best.after,borrowed:best.borrowed,reason:'phone_phrase_balance'});
  }
  if (rebalanceEvents.length===base.rebalanceEvents.length) return base;
  let maxMeasuredWidth=0;
  for (const line of lines) maxMeasuredWidth=Math.max(maxMeasuredWidth,width(line));
  if (!Number.isFinite(maxMeasuredWidth)) return base;
  return {...base,lines,rawEnds,rawStarts,rebalanceEvents,maxMeasuredWidth};
}
