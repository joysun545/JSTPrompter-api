// Display-only word layout. Semantic matching always receives the complete
// legacy alignment phrases. Words and numbers are never reparsed as ASR evidence.
const letter = /[\p{L}\p{N}]/u;
const punctuation = /\p{P}/u;
const opening = /[\p{Ps}\p{Pi}]/u;
const closing = /[\p{Pe}\p{Pf}]/u;
const asciiQuote = /["']/u;
// Same numeric scope as the accepted backend raw/canonical map. A number
// stays together even when it needs font fitting; this display preference is
// not proof it was spoken. No numeric value or ASR evidence is changed.
const numericToken = /[-−负]?[0-9零〇○一二两三四五六七八九十百千万亿]+(?:,[0-9]{3})*(?:[.点][0-9零〇○一二两三四五六七八九十百千万亿]+)?/gu;
const foldedNumeral = char => !!char && /^[0-9零〇○一二两三四五六七八九十百千万亿]$/u.test(char.normalize('NFKC'));

export function displayLetters(text) {
  return Array.from(String(text ?? '')).filter(char =>
    letter.test(char) || letter.test(char.normalize('NFKC'))).length;
}

function graphemes(text) {
  if (typeof Intl !== 'undefined' && typeof Intl.Segmenter === 'function') {
    try {
      const result = Array.from(new Intl.Segmenter(undefined, {granularity:'grapheme'}).segment(text), item => item.segment);
      if (result.every(item => typeof item === 'string' && item.length) && result.join('') === text) return result;
    } catch { /* Preserve raw text when a host has only partial Intl support. */ }
  }
  const result = [];
  let joinNext = false;
  for (const char of Array.from(text)) {
    if (result.length && (joinNext || char === '\u200d' || /[\p{M}\uFE0E\uFE0F]/u.test(char))) result[result.length-1] += char;
    else result.push(char);
    joinNext = char === '\u200d';
  }
  return result;
}

const foldedDigit = char => !!char && /^[0-9]$/u.test(char.normalize('NFKC'));

// P6 masks belong to one display layout and use Unicode code points, not
// JavaScript string offsets. Never drop an older gap during the same read.
export function validateUnconfirmedNumbers(lines, frame, previous) {
  const prior = previous?.epoch === frame.epoch ? previous : null;
  const known = prior?.unconfirmed_numbers || [];
  if (!Object.hasOwn(frame,'unconfirmed_numbers')) return known.length ? null : [];
  const ranges = frame.unconfirmed_numbers;
  if (!Array.isArray(ranges) || ranges.length > 32 || ranges.length < known.length) return null;
  if (ranges.length > known.length && (frame.source !== 'committed' ||
      !frame.advanced || !frame.fresh || frame.reset)) return null;
  const result = [];
  for (const item of ranges) {
    if (!item || typeof item !== 'object' || Array.isArray(item)) return null;
    const {line_index:row,start,end} = item;
    if (!Number.isInteger(row) || row < 0 || row >= lines.length || row > frame.line_index ||
        !Number.isSafeInteger(start) || !Number.isSafeInteger(end) || start < 0 ||
        end <= start || end-start > 9 || (row === frame.line_index && end > frame.raw_char_count))
      return null;
    const priorItem = known[result.length], last = result.at(-1);
    if (priorItem) {
      if (priorItem.line_index !== row || priorItem.start !== start || priorItem.end !== end) return null;
    } else if (prior && (row < prior.line_index ||
                         (row === prior.line_index && start < prior.raw_char_count))) return null;
    if (last && (row < last.line_index || (row === last.line_index && start < last.end))) return null;
    const chars = Array.from(lines[row]);
    const left = chars[start-1]?.normalize('NFKC') || '', right = chars[end]?.normalize('NFKC') || '';
    if (end > chars.length || !/^(?:0|[1-9][0-9]{0,8})$/u.test(chars.slice(start,end).join('')) ||
        /[a-z0-9_−负-]/iu.test(left) || /[a-z0-9_]/iu.test(right) ||
        (/[.,点]/u.test(left) && foldedDigit(chars[start-2])) ||
        (/[.,点]/u.test(right) && foldedDigit(chars[end+1]))) return null;
    result.push(Object.freeze({line_index:row,start,end}));
  }
  return Object.freeze(result);
}

function thousandsMarks(chars) {
  // This one-character folded view keeps source codepoint offsets intact and
  // avoids rescanning a long grouped number for every comma it contains.
  const folded = chars.map(char => {
    const value = char.normalize('NFKC');
    return /^[0-9,]$/u.test(value) ? value : ' ';
  }).join('');
  const result = new Set();
  for (const match of folded.matchAll(/(^|[^0-9])([0-9]{1,3}(?:,[0-9]{3})+)(?![0-9])/gu)) {
    const first = match.index + match[1].length;
    for (let i = first; i < first + match[2].length; i++) if (folded[i] === ',') result.add(i);
  }
  return result;
}

function numericMark(chars, index, commas) {
  const char = chars[index].normalize('NFKC');
  if (char === '.' && foldedDigit(chars[index-1]) && foldedDigit(chars[index+1])) return true;
  // Keep actual thousands groups, not an arbitrary comma between two digits.
  if (char === ',' && commas.has(index)) return true;
  // A numeric sign is part of its number; it is not a spoken phrase separator.
  return (char === '-' || char === '−') && foldedNumeral(chars[index+1]) && !foldedNumeral(chars[index-1]);
}

function modelRanges(text) {
  // Only compact letter+digit identifiers qualify. This narrowly permits the
  // internal connectors of a model such as JS-TP-2026-A; it is not URL/email
  // punctuation handling. All original codepoints and offsets are retained.
  const chars = Array.from(text), owners = [], utf16 = [];
  let folded = '', raw = 0;
  chars.forEach((char,index) => {
    utf16.push(raw); raw += char.length;
    const value = char.normalize('NFKC'); folded += value;
    for (let i=0;i<value.length;i++) owners.push(index);
  });
  utf16.push(raw);
  const result = [];
  for (const match of folded.matchAll(/[A-Za-z0-9]+(?:[-_.][A-Za-z0-9]+)*/gu)) {
    const value = match[0], before = folded[match.index-1] || '', after = folded[match.index+value.length] || '';
    if (!/[A-Za-z]/u.test(value) || !/[0-9]/u.test(value) ||
        /[@/\\]/u.test(before) || /[@/\\]/u.test(after) || /^www\./iu.test(value)) continue;
    const first = owners[match.index], last = owners[match.index+value.length-1];
    if (first === undefined || last === undefined) continue;
    result.push({start:utf16[first],end:utf16[last+1],cpStart:first,cpEnd:last+1,kind:'model'});
  }
  return result;
}

function hardSegments(text, hardBreakOffsets) {
  const chars = Array.from(text);
  const commas = thousandsMarks(chars);
  const modelMarks = new Set();
  for (const span of modelRanges(text)) for (let i=span.cpStart;i<span.cpEnd;i++) modelMarks.add(i);
  const breaks = new Set(hardBreakOffsets.filter(value => Number.isInteger(value) && value > 0 && value < chars.length));
  const result = [];
  const quotes = [];
  let buffer = '', bufferLetters = 0, offset = 0, pendingOpening = false;
  const flush = (end = false) => {
    if (bufferLetters) { result.push(buffer); buffer = ''; bufferLetters = 0; pendingOpening = false; }
    else if (end && result.length) { result[result.length-1] += buffer; buffer = ''; pendingOpening = false; }
    // Leading markers are retained until a readable phrase arrives.
  };
  for (const unit of graphemes(text)) {
    if (breaks.has(offset)) flush();
    const char = Array.from(unit)[0];
    let kind = /[\u2028\u2029]/u.test(char) ? 'stop' : 'plain';
    if (punctuation.test(char) && !numericMark(chars,offset,commas) && !modelMarks.has(offset)) {
      if (asciiQuote.test(char)) {
        if (quotes[quotes.length-1] === char) { quotes.pop(); kind = 'close'; }
        else { quotes.push(char); kind = 'open'; }
      } else if (opening.test(char)) kind = 'open';
      else if (closing.test(char)) kind = 'close';
      else kind = 'stop';
    }
    if (kind === 'open') { flush(); pendingOpening = true; }
    buffer += unit;
    bufferLetters += displayLetters(unit);
    if (kind === 'stop' || kind === 'close') {
      if (bufferLetters) flush();
      else if (!pendingOpening && result.length) { result[result.length-1] += buffer; buffer = ''; }
    }
    offset += Array.from(unit).length;
  }
  flush(true);
  return result;
}

// Small, explicit vocabulary for terms the platform word dictionary commonly
// splits into single characters. These are lexical units, not whole sentences.
const domainWords = Object.freeze([
  '生命周期码','生命周期','供应商','控制器','成品库','终端用户',
  '提词器','摄像头','麦克风','数据库',
  '领用','入库','出库','售后','设备','物料','生产','库存','采购',
  '厂家','库房','商家','用户','数据','平台','批次','关联','维修','召回','存放','处置'
].sort((a,b) => b.length-a.length || a.localeCompare(b)));
let cachedWordConstructor = null, cachedWordSegmenter = null;

// The word segmenter can emit multiple pieces of one logistics term.
// Only combine whole pieces, never a suffix or prefix of a neighbouring word.
const compoundWords = Object.freeze([
  '零部件','零配件','紧固件','易损件','收货','发货','退货','换货','验货','备货','进货','补货'
]);

// Some small dictionaries also split the neighbouring words into single
// characters. Do not give the conflicting middle pair priority in that case.
const adjacentWord = /^(?:回收|查收|验收|代收|签收|应收|开发|批发|货款|货物|货架|货品|货运)$/u;
const modifier = /^(?:问题|关键|通用|专用|核心|重要|新型|主要|合格|故障|异常|损坏|备用|原有)$/u;

function domainRanges(text, vocabulary = domainWords) {
  const result = [];
  for (const word of vocabulary) {
    let offset = -1;
    while ((offset = text.indexOf(word,offset+1)) !== -1) result.push({start:offset,end:offset+word.length,kind:'domain'});
  }
  return result;
}

function fallbackWordRanges(text, domains) {
  // Without a word dictionary, keep unknown letter runs conservatively whole.
  // Known domain words can separate those runs. This avoids pretending that a
  // one-character fallback has found correct Chinese word boundaries.
  const result = [];
  for (const match of text.matchAll(/[\p{L}\p{N}\p{M}]+/gu)) {
    const end = match.index+match[0].length;
    const candidates = domains.filter(item => item.start >= match.index && item.end <= end)
      .sort((a,b) => a.start-b.start || b.end-a.end);
    let cursor = match.index;
    for (const item of candidates) {
      if (item.start < cursor) continue;
      if (cursor < item.start) result.push({start:cursor,end:item.start,kind:'fallback-run'});
      result.push(item); cursor = item.end;
    }
    if (cursor < end) result.push({start:cursor,end,kind:'fallback-run'});
  }
  return result;
}

function wordRanges(text, domains) {
  try {
    const Constructor = typeof Intl !== 'undefined' ? Intl.Segmenter : null;
    if (typeof Constructor !== 'function') throw new Error('No word segmenter');
    if (Constructor !== cachedWordConstructor || !cachedWordSegmenter) {
      const candidate = new Constructor('zh-CN',{granularity:'word'});
      cachedWordConstructor = Constructor; cachedWordSegmenter = candidate;
    }
    const entries = Array.from(cachedWordSegmenter.segment(text));
    let offset = 0;
    for (const entry of entries) {
      if (!entry || typeof entry.segment !== 'string' || !entry.segment.length ||
          entry.index !== offset || text.slice(offset,offset+entry.segment.length) !== entry.segment ||
          typeof entry.isWordLike !== 'boolean') throw new Error('Invalid word segmentation');
      offset += entry.segment.length;
    }
    if (offset !== text.length) throw new Error('Incomplete word segmentation');
    return {mode:'intl+domain',degraded:false,ranges:entries.filter(item => item.isWordLike)
      .map(item => ({start:item.index,end:item.index+item.segment.length,kind:'word'}))};
  } catch {
    return {mode:'dictionary-fallback',degraded:true,ranges:fallbackWordRanges(text,domains)};
  }
}

function wordAtoms(text) {
  const units = graphemes(text), starts = [], ends = [];
  let offset = 0;
  for (const unit of units) { starts.push(offset); offset += unit.length; ends.push(offset); }
  const legal = Array(units.length+1).fill(true);
  const protectedKinds = Array.from({length:units.length},() => new Set());
  const protect = (first,last,kind) => {
    if (!Number.isInteger(first) || !Number.isInteger(last) || first < 0 || last >= units.length) return;
    for (let i=first;i<=last;i++) {
      protectedKinds[i].add(kind);
      if (i > first) legal[i] = false;
    }
  };
  const upperBound = (values,value) => {
    let low = 0, high = values.length;
    while (low < high) { const middle = (low+high) >>> 1;
      if (values[middle] <= value) low = middle+1; else high = middle;
    }
    return low;
  };
  const lowerBound = (values,value) => {
    let low = 0, high = values.length;
    while (low < high) { const middle = (low+high) >>> 1;
      if (values[middle] < value) low = middle+1; else high = middle;
    }
    return low;
  };
  const rawRange = (start,end,kind) => {
    // Word engines report UTF-16 indexes. Map touched code units to original
    // graphemes; no normalized string is substituted into the manuscript.
    const first = upperBound(ends,start), last = lowerBound(starts,end)-1;
    if (start < end) protect(first,last,kind);
  };
  const domains = domainRanges(text), models = modelRanges(text), words = wordRanges(text,[...domains,...models]);
  for (const item of [...words.ranges,...domains,...models]) rawRange(item.start,item.end,item.kind);

  // Numeric atoms override narrower word boundaries. Mapping every NFKC code
  // unit back to its source grapheme protects fullwidth/expanded numerals too.
  let folded = '';
  const owners = [];
  units.forEach((unit,index) => {
    const value = unit.normalize('NFKC'); folded += value;
    for (let i=0;i<value.length;i++) owners.push(index);
  });
  for (const match of folded.matchAll(numericToken)) {
    protect(owners[match.index],owners[match.index+match[0].length-1],'numeric');
  }

  // Use the original UTF-16 host offsets and respect every existing protected
  // range, including model codes, numerals and conservative fallback runs.
  for (const {start,end} of domainRanges(text,compoundWords)) {
    const first = upperBound(ends,start), after = lowerBound(starts,end);
    if (starts[first] !== start || ends[after-1] !== end || !legal[first] || !legal[after]) continue;
    if (adjacentWord.test(text.slice(start-1,start+1)) || adjacentWord.test(text.slice(end-1,end+1))) continue;
    if (legal.slice(first+1,after).some(Boolean)) protect(first,after-1,'compound');
  }

  const raw = [];
  for (let first=0;first<units.length;) {
    let end=first+1;
    while (end<units.length && !legal[end]) end++;
    const kinds = new Set();
    for (let i=first;i<end;i++) for (const kind of protectedKinds[i]) kinds.add(kind);
    const value = units.slice(first,end).join('');
    raw.push({text:value,count:displayLetters(value),kinds:Array.from(kinds)});
    first=end;
  }
  // Zero-letter opening markers/whitespace retain exactly the accepted raw
  // ownership: leading text accompanies the next word; the rest stays left.
  const atoms = [];
  let prefix = '';
  for (const item of raw) {
    if (item.count) { atoms.push({...item,text:prefix+item.text}); prefix = ''; }
    else if (prefix) prefix += item.text;
    else if (atoms.length) atoms[atoms.length-1].text += item.text;
    else prefix += item.text;
  }
  if (prefix && atoms.length) atoms[atoms.length-1].text += prefix;
  return {atoms,mode:words.mode,degraded:words.degraded};
}

const textOf = atoms => atoms.map(atom => atom.text).join('');
const countOf = atoms => atoms.reduce((total,atom) => total+atom.count,0);

function rebalanceWholeWords(rows,fits,cap) {
  if (rows.length < 2) return null;
  const previous = rows[rows.length-2], last = rows[rows.length-1];
  const joined = [...previous,...last], total = countOf(joined);
  const originalCut = previous.length, original = [countOf(previous),countOf(last)];
  // Retain the earlier preference when it is legal, but word completeness is
  // the hard condition. A three-letter word may move as a whole instead of
  // tearing two letters away merely to recreate an 8+7 shape.
  const desiredHead = total <= cap ? Math.ceil(total/2) :
    (total-cap <= 5 ? Math.max(1,cap-2) : cap);
  let best = {cut:originalCut,head:previous,tail:last,score:Infinity};
  for (let cut=1;cut<joined.length;cut++) {
    const head = joined.slice(0,cut), tail = joined.slice(cut);
    if (!fits(head) || !fits(tail)) continue;
    const a = countOf(head), b = total-a;
    const score = Math.abs(a-desiredHead)*2 + Math.abs(a-b)*.5 +
      (b <= 2 ? 5 : 0) + (a <= 2 ? 5 : 0);
    if (score < best.score || (score === best.score && Math.abs(cut-originalCut) < Math.abs(best.cut-originalCut))) {
      best = {cut,head,tail,score};
    }
  }
  // A short modifier can stay with the noun in a possessive phrase. This is
  // only a layout preference, never a new indivisible span.
  const [noun, particle] = best.tail;
  if (countOf(best.head) < desiredHead && modifier.test(best.head.at(-1)?.text) &&
      noun?.kinds.includes('compound') && noun.count >= 3 &&
      /^[\p{Script=Han}]+$/u.test(noun.text) && particle?.text === '的') {
    const head=best.head.slice(0,-1), tail=[best.head.at(-1),...best.tail];
    if (countOf(head) >= 4 && fits(head) && fits(tail)) best={head,tail,cut:head.length};
  }
  return {...best,before:original,after:[countOf(best.head),countOf(best.tail)],
    borrowed:original[0]-countOf(best.head)};
}

// Phrase boundaries are preferences only. They cannot change word atoms,
// punctuation ownership, paragraph breaks, or the number of display rows.
const counter = /(?:[台件套辆个份批组张位人本支箱包条项次只块名家种笔类款吨米元秒天年月日户对部]|批次|公斤|千克|毫米|厘米|公里|小时|分钟|台套)/u;
const countUnit = new RegExp('^(?:[某每第])?'+numericToken.source+'('+counter.source+')?$','u');
const unitOnly = new RegExp('^'+counter.source+'$','u');
const countedNoun = /^(?:设备|机组|控制器|零配件|零部件|配件|产品|物料|货物|订单|合同|客户|用户|问题|方案)$/u;
const compoundVerb = /^(?:卖出|买入|售出|发出|寄出|退回|收回|入库|出库|交付|返厂|返修|流转|换新|供货|采购|销售|购买|生产|提供|签收|安装|发货|收货|激活|召回|注册|下单|交接|付款|回款)(?:了|过|着)?$/u;
const compoundNoun = /^(?:生产计划|生产批次|终端交付|终端销售|质量追溯|售后服务|渠道库存|销售渠道|经销商|现金流|闭环|一机一码)$/u;

function phraseCuts(atoms) {
  const avoid = new Set(), nouns = new Set();
  const forms = atoms.map(a => a.text.normalize('NFKC').trim().replace(/^[\p{Ps}\p{Pi}"']+|\p{P}+$/gu,''));
  for (let i=0; i<atoms.length-1; i++) {
    if (atoms[i].kinds.includes('model')) continue;
    // A word segmenter may emit either 十 / 台 or 十台. Keep the counter
    // with the number first, and with the counted noun when both can fit.
    const count = atoms[i].kinds.includes('numeric') && countUnit.exec(forms[i]);
    if (count && (count[1] || unitOnly.test(forms[i+1]))) {
      const unit = count[1] ? i : i+1;
      if (unit !== i) avoid.add(unit);
      if (forms[i-1] === '第') avoid.add(i);
      if (countedNoun.test(forms[unit+1])) nouns.add(unit+1);
    }
    // Match complete word pieces only. Never join part of a longer word or
    // reinterpret an overlapping pair such as the 发 in 开发 / 出口.
    let term = forms[i];
    for (let j=i+1; j<atoms.length && term.length<4; j++) {
      term += forms[j];
      if (!(compoundVerb.test(term) || compoundNoun.test(term)) ||
          adjacentWord.test((forms[i-1]?.at(-1) || '')+term[0]) ||
          adjacentWord.test(term.at(-1)+(forms[j+1]?.[0] || ''))) continue;
      for (let k=i+1; k<=j; k++) avoid.add(k);
    }
  }
  return index => avoid.has(index) ? 2 : nouns.has(index) ? 1 : 0;
}

function preferWholePhrases(rows,atoms,fits,segment,events) {
  const cost = phraseCuts(atoms);
  let start = 0;
  for (let i=0; i<rows.length-1; i++) {
    const left = rows[i], right = rows[i+1], current = cost(start+left.length);
    if (!current) { start += left.length; continue; }
    const joined = [...left,...right], before = [countOf(left),countOf(right)];
    let best = null;
    for (let cut=1; cut<joined.length; cut++) {
      const penalty = cost(start+cut);
      if (penalty >= current) continue;
      const head = joined.slice(0,cut), tail = joined.slice(cut);
      const a = countOf(head), b = countOf(tail);
      if (Math.min(a,b)<3 || !fits(head) || !fits(tail)) continue;
      // Prefer a clear boundary, then a balanced pair close to the old cut.
      const move = Math.abs(a-before[0]), score = Math.abs(a-b)+move;
      if (!best || penalty<best.penalty || (penalty===best.penalty &&
          (score<best.score || (score===best.score && move<best.move))))
        best = {head,tail,penalty,score,move,after:[a,b]};
    }
    if (best) {
      rows[i] = best.head; rows[i+1] = best.tail;
      events.push({segment,before,after:best.after,borrowed:before[0]-best.after[0],
        reason:'whole_phrase_balance'});
    }
    start += rows[i].length;
  }
}

const phraseLayoutDefault = typeof location === 'undefined' ||
  new URLSearchParams(location.search).get('phraseLayout') !== '0';

export function layoutDisplayRows(alignmentLines, {
  maxChars = 10, maxWidth = Infinity, measureText = null, hardBreakOffsets = [],
  phraseLayout = phraseLayoutDefault
} = {}) {
  const requestedCap = Number(maxChars);
  const cap = Number.isFinite(requestedCap) ? Math.max(1,Math.min(10,Math.trunc(requestedCap))) : 10;
  const widthEnabled = Number.isFinite(maxWidth) && maxWidth > 0 && typeof measureText === 'function';
  const widthLimit = widthEnabled ? Number(maxWidth) : Infinity;
  let measurementFallback = false;
  const width = value => {
    if (!widthEnabled) return 0;
    let measured;
    try { measured = Number(measureText(value)); } catch { measured = NaN; }
    if (!Number.isFinite(measured) || measured < 0) { measurementFallback = true; return 0; }
    return measured;
  };
  const fits = atoms => countOf(atoms) <= cap && width(textOf(atoms)) <= widthLimit+0.01;
  const text = Array.from(alignmentLines || [],value => String(value)).join('');
  const lines = [], rebalanceEvents = [], wholeWordOverflowRows = [], wordBoundaryBreaks = [], wordSpans = [];
  const modes = new Set();
  let degraded = false, segmentIndex = 0, tokenOffset = 0;
  for (const segment of hardSegments(text,Array.from(hardBreakOffsets || []))) {
    const words = wordAtoms(segment), rows = [];
    modes.add(words.mode); degraded ||= words.degraded;
    for (const atom of words.atoms) {
      const end = tokenOffset+Array.from(atom.text).length;
      wordSpans.push({raw_start:tokenOffset,raw_end:end,text:atom.text,
        letter_count:atom.count,kinds:atom.kinds});
      wordBoundaryBreaks.push(end); tokenOffset = end;
    }
    let row = [];
    for (const atom of words.atoms) {
      if (row.length && !fits([...row,atom])) { rows.push(row); row = []; }
      // A single indivisible word/identifier/number may exceed the target.
      // The existing renderer fits its font; it is never cut into characters.
      row.push(atom);
    }
    if (row.length) rows.push(row);
    const balanced = rebalanceWholeWords(rows,fits,cap);
    if (balanced) {
      rows[rows.length-2] = balanced.head; rows[rows.length-1] = balanced.tail;
      rebalanceEvents.push({segment:segmentIndex,before:balanced.before,after:balanced.after,
        borrowed:balanced.borrowed,reason:balanced.borrowed ? 'whole_word_tail_balance' : 'word_boundary_preserved'});
    }
    if (phraseLayout && !words.degraded && rows.length>1 && !measurementFallback)
      preferWholePhrases(rows,words.atoms,group=>fits(group) && !measurementFallback,segmentIndex,rebalanceEvents);
    for (const atoms of rows) {
      const value = textOf(atoms), index = lines.length;
      lines.push(value);
      if (atoms.length === 1 && !fits(atoms)) wholeWordOverflowRows.push({line_index:index,
        text:value,word_count:atoms.length,letter_count:countOf(atoms),reason:countOf(atoms)>cap ? 'word_exceeds_target' : 'word_exceeds_width'});
    }
    segmentIndex++;
  }
  const rawStarts = [], rawEnds = [];
  let offset = 0;
  for (const line of lines) { rawStarts.push(offset); offset += Array.from(line).length; rawEnds.push(offset); }
  for (const item of wholeWordOverflowRows) {
    item.raw_start = rawStarts[item.line_index]; item.raw_end = rawEnds[item.line_index];
  }
  const maxMeasuredWidth = lines.reduce((maximum,line) => Math.max(maximum,width(line)),0);
  return {lines,rawStarts,rawEnds,maxChars:cap,maxWidth:widthLimit,rebalanceEvents,
    widthMeasurementEnabled:widthEnabled,measurementFallback,maxMeasuredWidth,
    wordBoundaryMode:modes.size>1 ? 'mixed' : (modes.values().next().value || 'none'),
    wordBoundaryDegraded:degraded,wordBoundaryBreaks,wordSpans,
    wholeWordOverflow:wholeWordOverflowRows.length>0,wholeWordOverflowRows,
    needsFit:measurementFallback || maxMeasuredWidth>widthLimit+0.01 || lines.some(line => displayLetters(line)>cap)};
}
