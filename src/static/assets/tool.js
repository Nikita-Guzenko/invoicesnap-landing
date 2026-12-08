/* InvoiceSnap free form (NIK-547, 8 Nov 2026). One document model feeds the live paper, PDF, Word and Excel.
   No libraries and no form data on the network: gate_browser.py fails a page if a typed value appears in any request.
   Country facts come from a law record (data/law/<locale>.json) in the page config, never from this file: tax modes,
   labels, notes, currency, decimals, date order, paper size, text direction. tests/fixtures holds German, Arabic, Japanese and Korean records.
   PDF fonts (5 Dec 2026, NIK-865; 6 Dec 2026, NIK-866, NIK-867): text that base Helvetica + WinAnsi (Latin-1) can show stays Helvetica,
   and the page loads no font. Other letters use FONTS below: Noto Sans JP/KR/SC/TC/LatinExt/Arabic/Hebrew/LGC/Deva/Thai subsets built by
   fonts/build_fonts.py into /assets/fonts/ (SIL OFL, OFL.txt). A font is fetched only when the PDF text holds a letter WinAnsi
   cannot show, and only an entry whose `may` range matches it: at the download click, or after the first edit. Order: the page
   law locale, then the script, then the reader's browser language for Han, then LGC (non-CJK) / SC. Each font goes into the PDF as Type0/CIDFontType2, Identity-H, CIDToGIDMap
   Identity, with /W widths and a ToUnicode CMap (pdftotext gets the native text), cut to the glyphs used (glyf/loca rewrite).
   Arabic letters are contextually shaped into Presentation Forms-B (including Lam-Alef ligatures U+FEF5..U+FEFC mapped as
   single-codepoint ToUnicode entries so pdftotext keeps logical letter order) and RTL lines (Arabic/Hebrew, plus L.dir==='rtl' layout mirroring) are reordered into visual order per
   line after logical wrapping. Devanagari (hi) and Thai (th) lazy-load vendored HarfBuzz WASM (/assets/fonts/hb.wasm, MIT, LICENSE-harfbuzzjs.txt)
   for GSUB/GPOS shaping with /Span /ActualText for exact Unicode extraction; non-shaped pages never fetch hb.wasm.
   Bold in an embedded font = fill + stroke (2 Tr): one weight per script. If a fetch or a parse fails, or the fetch takes over
   12 s (FONT_MS), the PDF falls back cleanly and the pdf_lost warning names the letters; the download never breaks. gate_browser.py blocks pages that lose letters. */
(function(){
'use strict';
var C=JSON.parse(document.getElementById('tool-cfg').textContent),L=C.law,U=L.ui,TAX=L.tax;
var $=function(s,r){return (r||document).querySelector(s)},$$=function(s,r){return [].slice.call((r||document).querySelectorAll(s))};
var S=JSON.parse(JSON.stringify(C.sample));
/* Fresh documents use the user's local day, once (NIK-862, 5 Dec 2026).
   Keep this outside bind/render: edited dates, cleared fields and restored page state must stay intact. */
var today=new Date(),localDay=today.getFullYear()+'-'+String(today.getMonth()+1).padStart(2,'0')+'-'+String(today.getDate()).padStart(2,'0');
['date','svc','start'].forEach(function(k){if(Object.prototype.hasOwnProperty.call(S,k))S[k]=localDay});
/* Minor unit (NIK-865, 5 Dec 2026): law fmt.decimals (0 for JPY, KRW) rounds every amount, prints it, and sets Excel ROUND and
   number formats. tool_pages.py money() prints the same text for the server paper; gate_browser.py compares both with Intl. */
var DEC=L.fmt.decimals!=null?+L.fmt.decimals:2,UNIT=Math.pow(10,DEC);
var money=new Intl.NumberFormat(L.locale,{style:'currency',currency:L.currency,minimumFractionDigits:DEC,maximumFractionDigits:DEC});
var num=new Intl.NumberFormat(L.locale,{maximumFractionDigits:2});
var unitMoney=new Intl.NumberFormat(L.locale,{style:'currency',currency:L.currency,minimumFractionDigits:DEC,maximumFractionDigits:Math.max(DEC,4)});
function fm(n){return money.format(n||0)}
/* A unit price can be below a cent: 0.875 per word must not print as 0.88 beside 1,000 words = 875.00. */
function fu(n){return unitMoney.format(n||0)}
function fd(v){if(!v)return '';var p=v.split('-');return L.dateFmt.replace('Y',p[0]).replace('M',p[1]).replace('D',p[2])}
function esc(s){return String(s==null?'':s).replace(/[&<>"]/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]})}
function addDays(v,d){if(!v||d===''||d==null)return '';var t=new Date(v+'T12:00:00Z'),n=Math.max(-36500,Math.min(36500,parseNum(d)));if(isNaN(t))return '';t.setUTCDate(t.getUTCDate()+n);return t.toISOString().slice(0,10)}
/* toPrecision: 102*8.25/100 is 8.414999... in floating point, and must round to 8.42 like Excel and tool_pages.py (review, 9 Nov 2026).
   The step is the currency minor unit (UNIT = 10^DEC), so yen and won round to whole units. */
function cents(n){return Math.round(+(n*UNIT).toPrecision(12))/UNIT}
/* People type "1,250.50", "$100", "8.25%", "2 hrs" or, in another country, "1.250,50". With both marks the last one is the decimal.
   With one mark: the country's decimal mark is decimal; the other mark is thousands only in groups of 3 digits, so "1,5" stays 1.5. */
/* Anything else ("1/2", "5-10", "1.2.3", "approx. 100") is not guessed: it counts as 0 and the form says to check it (review, 9 Nov 2026). */
function normDigits(v){return String(v==null?'':v).replace(/[\u0660-\u0669]/g,function(c){return String(c.charCodeAt(0)-0x0660)}).replace(/\u066B/g,'.').replace(/\u066C/g,',').replace(/\u066A/g,'%')}
var NUM_OK=/^[\p{Sc}]?\s*-?(\d{1,3}([.,]\d{3})+([.,]\d+)?|\d{1,2}(,\d{2})+,\d{3}(\.\d+)?|\d+([.,]\d+)?|[.,]\d+)\s*(%|\p{Sc}|\p{L}{1,8}\.?)?$/u;
function numOk(v){return NUM_OK.test(normDigits(v).trim())}
function parseNum(v){if(!numOk(v))return 0;var s=normDigits(v).replace(/[^\d.,-]/g,'');var dot=s.lastIndexOf('.'),com=s.lastIndexOf(','),dec,lawDec=normDigits(L.fmt.decimal);
 if(dot>=0&&com>=0)dec=dot>com?'.':',';else if(dot<0&&com<0)dec='';else{var one=dot>=0?'.':',';dec=(one===lawDec&&s.indexOf(one)===s.lastIndexOf(one))||!(new RegExp('^-?\\d{1,3}(\\'+one+'\\d{3})+$').test(s)||(one===','&&/^-?\d{1,2}(,\d{2})+,\d{3}$/.test(s)))?one:''}
 var parts=dec?[s.slice(0,s.lastIndexOf(dec)),s.slice(s.lastIndexOf(dec)+1)]:[s,''];return +(parts[0].replace(/[.,]/g,'')+'.'+parts[1])||0}
/* A percent in a totals line uses the law's decimal mark: "14,975%" in fr-CA. tool_pages.py pct() prints the same (NIK-865, 5 Dec 2026). */
function pct(v){return String(parseNum(v)).replace('.',L.fmt.decimal)}
function mode(s){return TAX.type==='modes'?TAX.modes[s.mode]:null}
function totals(s){var t={net:0,labor:0,mat:0,tax:0};
 s.items.forEach(function(i){var a=cents(parseNum(i.q)*parseNum(i.r));t.net+=a;if(i.k==='L')t.labor+=a;else t.mat+=a});
 t.net=cents(t.net);t.labor=cents(t.labor);t.mat=cents(t.mat);var m=mode(s);
 if(m)t.tax=cents(t.net*m.rate/100);else{var base=(C.taxBase&&s.taxOn==='parts')?t.mat:t.net;t.tax=cents(base*parseNum(s.rate)/100)}
 t.gross=cents(t.net+t.tax);t.paid=cents(parseNum(s.paid));t.balance=cents(t.gross-t.paid);
 t.deposit=cents(t.gross*parseNum(s.depositPct)/100);return t}
/* A note in a law record may hold {labor}, {laborGross} or {due}; "when" limits it to one form choice. */
function lawNotes(s,t,due){var m=mode(s),out=[];if(m&&m.note)out.push(m.note);
 (L.notes||[]).forEach(function(n){var ok=Object.keys(n.when||{}).every(function(k){return s[k]===n.when[k]});if(!ok)return;
  out.push(n.text.replace('{labor}',fm(t.labor)).replace('{laborGross}',fm(m&&m.rate?cents(t.labor*(1+m.rate/100)):t.labor)).replace('{due}',fd(due)))});return out}
function compose(s,t){var k=C.kind,due=k==='estimate'?'':addDays(s.date,s.dueDays),m=mode(s),tot=[],meta,sec=[],notes=[];
 if(C.split)tot.push([U.labor_total,fm(t.labor)],[U.parts_total,fm(t.mat)]);
 tot.push([U.net,fm(t.net)]);
 if(m){if(m.line)tot.push([m.line,fm(t.tax)])}else if(parseNum(s.rate))tot.push([U.taxLine+' '+pct(s.rate)+'%'+(C.taxBase&&s.taxOn==='parts'?' ('+U.parts_short+')':''),fm(t.tax)]);
 tot.push([(m&&m.total)||(k==='estimate'?U.estimate_total:U.gross),fm(t.gross),1]);
 if(k==='estimate'){if(parseNum(s.depositPct))tot.push([U.deposit_line+' '+pct(s.depositPct)+'%',fm(t.deposit)])}
 else if(t.paid){tot.push([U.paid_line,fm(t.paid)],[U.balance_line,fm(t.balance),1])}
 if(k==='estimate'){meta=[[U.est_no,s.no],[U.est_date,fd(s.date)],[U.valid_until,fd(addDays(s.date,s.validDays))],[U.start_date,fd(s.start)]];
  if(s.scope)sec.push([U.scope,s.scope]);if(s.exclusions)sec.push([U.exclusions,s.exclusions])}
 else if(k==='freelance'){meta=[[U.inv_no,s.no],[U.inv_date,fd(s.date)],[U.project,s.project],[U.due_date,fd(due)]];
  if(s.rights)sec.push([U.rights,s.rights]);if(s.lateFee)sec.push([U.late_fee,s.lateFee])}
 /* NIK-959, 8 Dec 2026: a receipt records a payment already made: no due date, the payment method is a meta row. Words come from the page (tool_pages.page_law). */
 else if(k==='receipt')meta=[[U.rcpt_no,s.no],[U.paid_date,fd(s.date)],[U.service_date,fd(s.svc)],[U.pay_method,s.pay]];
 else meta=[[U.inv_no,s.no],[U.inv_date,fd(s.date)],[U.service_date,fd(s.svc)],[U.due_date,fd(due)]];
 notes=lawNotes(s,t,due);if(s.terms)notes.push(s.terms);if(s.pay&&k!=='receipt')notes.push(U.pay_by+': '+s.pay);
 return {title:(k==='estimate'?U.title_estimate:k==='receipt'?U.title_receipt:'')||U.title_invoice,from:[s.bizName,s.bizAddr,s.bizId,s.bizContact].filter(Boolean),
  toLabel:(k==='estimate'?U.prepared_for:k==='receipt'?U.received_from:'')||U.bill_to,to:[s.custName,s.custAddr,s.siteAddr&&s.siteAddr!==s.custAddr?U.service_at+': '+s.siteAddr:''].filter(Boolean),
  meta:meta.filter(function(x){return x[1]}),metaAll:meta,tot:tot,sections:sec,notes:notes,accept:k==='estimate'?U.accept_line:''}}
function doc(s){var t=totals(s),d=compose(s,t);d.rows=s.items.filter(function(i){return i.d||i.q||i.r}).map(function(i){var q=parseNum(i.q),r=parseNum(i.r);return {d:i.d,q:num.format(q),u:i.u||'',r:fu(r),a:fm(cents(q*r)),qn:q,rn:r,k:i.k}});d.t=t;return d}
/* The blank PDF is for filling in by hand: labels and ruled lines, no $0.00 (review, 9 Nov 2026). */
function blankDoc(s){var d=doc(s),B='______________',k=C.kind,tot=[];d.from=[U.your_biz,B+B,B+B];d.to=[B+B,B+B];d.meta=d.metaAll.map(function(m){return [m[0],B]});
 d.rows=[];for(var i=0;i<12;i++)d.rows.push({d:'',q:'',u:'',r:'',a:''});
 tot.push([U.net,B],[U.taxLine,B],[k==='estimate'?U.estimate_total:U.gross,B,1]);if(k==='estimate')tot.push([U.deposit_line,B]);else tot.push([U.paid_line,B],[U.balance_line,B,1]);d.tot=tot;
 d.sections=k==='estimate'?[[U.scope,B+B+B+B],[U.exclusions,B+B+B+B]]:k==='freelance'?[[U.rights,B+B+B+B],[U.late_fee,B+B+B+B]]:[];d.notes=k==='receipt'?[]:[U.pay_by+': '+B+B];return d}
function blank(){var s=JSON.parse(JSON.stringify(C.sample));Object.keys(s).forEach(function(k){if(k==='items')s.items=[{d:'',q:'',u:'',r:'',k:'L'},{d:'',q:'',u:'',r:'',k:'M'},{d:'',q:'',u:'',r:'',k:'M'},{d:'',q:'',u:'',r:'',k:'M'}];else if(C.keepOnClear.indexOf(k)<0)s[k]=''});return s}

/* ---------- form ---------- */
function bind(){$$('[data-f]').forEach(function(el){var k=el.getAttribute('data-f');
  if(el.type==='radio')el.checked=(S[k]===el.value);else el.value=S[k]==null?'':S[k];
  if(el.dataset.bound)return;el.dataset.bound='1';
  el.addEventListener(el.type==='radio'?'change':'input',function(){if(el.type==='radio'&&!el.checked)return;S[k]=el.value;render()})})}
function rowHTML(it){return '<label class="d"><span>'+U.desc+'</span><input data-i="d" value="'+esc(it.d)+'"></label><label class="q"><span>'+U.qty+'</span><input data-i="q" inputmode="decimal" value="'+esc(it.q)+'"></label><label class="u"><span>'+U.unit+'</span><input data-i="u" value="'+esc(it.u)+'"></label><label class="p"><span>'+U.price+'</span><input data-i="r" inputmode="decimal" value="'+esc(it.r)+'"></label>'+(C.split?'<label class="k"><span>'+U.kind+'</span><select data-i="k"><option value="L"'+(it.k==='L'?' selected':'')+'>'+U.labor+'</option><option value="M"'+(it.k!=='L'?' selected':'')+'>'+U.material+'</option></select></label>':'')+'<button type="button" class="x" aria-label="'+esc(U.remove)+'">×</button>'}
function rows(){var box=$('#items');box.innerHTML='';S.items.forEach(function(it,i){var r=document.createElement('div');r.className='row'+(C.split?'':' nosplit');r.innerHTML=rowHTML(it);
  $$('[data-i]',r).forEach(function(el){el.addEventListener(el.tagName==='SELECT'?'change':'input',function(){it[el.getAttribute('data-i')]=el.value;render()})});
  $('.x',r).addEventListener('click',function(){S.items.splice(i,1);rows();render()});box.appendChild(r)})}
function addItem(d,q,u,r,k){S.items.push({d:d,q:q,u:u,r:r,k:k});rows();render();var last=$('#items .row:last-child');if(last)last.scrollIntoView({block:'nearest'});var st=$('#added');if(st)st.textContent=U.added+': '+d}

/* ---------- live paper ---------- */
function paperHTML(d){var h='<div class="p-top"><div><b class="p-co">'+esc(d.from[0]||U.your_biz)+'</b>'+d.from.slice(1).map(function(x){return '<div>'+esc(x)+'</div>'}).join('')+'</div><div class="p-title">'+esc(d.title)+'</div></div>';
 h+='<div class="p-mid"><div><div class="p-lab">'+esc(d.toLabel)+'</div>'+d.to.map(function(x){return '<div>'+esc(x)+'</div>'}).join('')+'</div><table class="p-meta">'+d.meta.map(function(m){return '<tr><th>'+esc(m[0])+'</th><td>'+esc(m[1])+'</td></tr>'}).join('')+'</table></div>';
 h+='<table class="p-items"><thead><tr><th>'+esc(U.desc)+'</th><th class="n">'+esc(U.qty)+'</th><th>'+esc(U.unit)+'</th><th class="n">'+esc(U.price)+'</th><th class="n">'+esc(U.amount)+'</th></tr></thead><tbody>'+d.rows.map(function(r){return '<tr><td>'+esc(r.d)+'</td><td class="n">'+r.q+'</td><td>'+esc(r.u)+'</td><td class="n">'+r.r+'</td><td class="n">'+r.a+'</td></tr>'}).join('')+'</tbody></table>';
 h+='<table class="p-tot">'+d.tot.map(function(x){return '<tr'+(x[2]?' class="b"':'')+'><th>'+esc(x[0])+'</th><td>'+esc(x[1])+'</td></tr>'}).join('')+'</table>';
 h+=d.sections.map(function(x){return '<p class="p-note"><b>'+esc(x[0])+':</b> '+esc(x[1])+'</p>'}).join('');
 h+=d.notes.map(function(n){return '<p class="p-note">'+esc(n)+'</p>'}).join('');
 if(d.accept)h+='<p class="p-note p-accept">'+esc(d.accept)+'</p>';return h}
/* Letters that the PDF cannot show: not WinAnsi, and no registry font has them (a loaded font answers from its cmap; one not
   loaded yet answers from its `may` range; a failed one answers no). NIK-865, 5 Dec 2026: was "any letter over 255". */
function lost(d){return needs(docText(d)).filter(function(ch){return !covered(ch)}).join(' ')}
function badNumber(){var vals=[S.rate,S.paid,S.depositPct];S.items.forEach(function(i){vals.push(i.q,i.r)});return vals.filter(function(v){return v!==''&&v!=null&&!numOk(v)})[0]||''}
var touched=false;
function render(){var d=doc(S);if(touched&&untried(needs(docText(d))))fontsFor(needs(docText(d))).then(function(){render()});$('#paper').innerHTML=paperHTML(d);$$('[data-total]').forEach(function(e){e.textContent=fm(d.t.gross)});
 var miss=C.required.filter(function(k){return k==='items'?!S.items.some(function(i){return i.d}):!S[k]}).map(function(k){return U.required[k]}),b=$('#missing'),gone=lost(d),badNum=badNumber();
 b.className=(miss.length||gone||badNum)?'miss':'miss ok';b.textContent=gone?U.pdf_lost.replace('{chars}',gone):badNum?U.bad_number.replace('{value}',badNum):(miss.length?(U.missing+': '+miss.join(', ')):U.complete);
 $$('[data-show]').forEach(function(e){var p=e.getAttribute('data-show').split('=');e.hidden=S[p[0]]!==p[1]})}

/* ---------- PDF: hand-written, so the page needs no library ---------- */
var W=[278,278,355,556,556,889,667,191,333,333,389,584,278,333,278,278,556,556,556,556,556,556,556,556,556,556,278,278,584,584,584,556,1015,667,667,722,722,667,611,778,722,278,500,667,556,833,722,778,667,778,722,667,611,722,667,944,667,667,611,278,278,278,469,556,333,556,556,500,556,556,278,556,556,222,222,500,222,833,556,556,556,556,333,500,278,556,500,722,500,500,500,334,260,334,584];
var PDFMAP={0x20AC:0x80,0x2013:0x96,0x2014:0x97,0x2022:0x95,0x201E:0x84,0x201C:0x93,0x201D:0x94,0x2018:0x91,0x2019:0x92,0x2026:0x85,0x2122:0x99,0x0160:0x8A,0x0161:0x9A,0x0152:0x8C,0x0153:0x9C,0x017D:0x8E,0x017E:0x9E,0x0178:0x9F};
/* Font registry (header): lang = page law locale or browser language; own = letters only this script uses; may = what the file can hold,
   used before it is loaded (afterwards its real cmap decides). Order matters for lang: zh-TW must meet TC before SC. */
var PUNCT=' -⁯€₩₫℀-⅏←-⇿①-⓿■-◿　-〿＀-￯';
var LPUNCT='\u2000-\u206F\u20A0-\u20CF\u2116\u2122';
var FONTS=[
 {id:'JP',file:'NotoSansJP-PDF.ttf',lang:/^ja/i,own:/[぀-ヿㇰ-ㇿｦ-ﾟ]/,may:new RegExp('[぀-ヿㇰ-ㇿ一-鿿'+PUNCT+']')},
 {id:'KR',file:'NotoSansKR-PDF.ttf',lang:/^ko/i,own:/[ᄀ-ᇿ㄰-㆏가-힣]/,may:new RegExp('[㄰-㆏가-힣'+PUNCT+']')},
 {id:'TC',file:'NotoSansTC-PDF.ttf',lang:/^zh-(TW|HK|MO|Hant)/i,own:null,may:new RegExp('[一-鿿'+PUNCT+']')},
 {id:'SC',file:'NotoSansSC-PDF.ttf',lang:/^zh/i,own:null,may:new RegExp('[一-鿿'+PUNCT+']')},
 {id:'LatinExt',file:'NotoSansLatinExt-PDF.ttf',lang:/^(pl|tr|cs|hu|ro|sv|nb|da|fi)/i,own:/[\u0100-\u024F\u1E00-\u1EFF\u20BA]/,may:new RegExp('[\\u0100-\\u024F\\u1E00-\\u1EFF\\u20BA\\u2212'+LPUNCT+']')},
 {id:'LGC',file:'NotoSansLGC-PDF.ttf',lang:/^(vi|el|ru|uk|sk|hr|ca)/i,own:/[\u0370-\u03FF\u0400-\u052F\u1F00-\u1FFF\u20AB\u20B4\u20BD\u2116]/,may:new RegExp('[\\u0100-\\u024F\\u0370-\\u03FF\\u0400-\\u052F\\u1E00-\\u1FFF'+LPUNCT+']')},
 {id:'Arabic',file:'NotoSansArabic-PDF.ttf',lang:/^ar/i,own:/[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF\uFB50-\uFDFF\uFE70-\uFEFC]/,may:/[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF\uFB50-\uFDFF\uFE70-\uFEFC]/},
 {id:'Hebrew',file:'NotoSansHebrew-PDF.ttf',lang:/^he/i,own:/[\u0590-\u05FF\uFB1D-\uFB4F\u20AA]/,may:/[\u0590-\u05FF\uFB1D-\uFB4F\u20AA]/},
 {id:'DEVA',file:'NotoSansDeva-PDF.ttf',lang:/^hi/i,own:/[\u0900-\u097F\uA8E0-\uA8FF]/,may:/[\u0900-\u097F\uA8E0-\uA8FF\u20B9]/,shape:true,script:'Deva'},
 {id:'THAI',file:'NotoSansThai-PDF.ttf',lang:/^th/i,own:/[\u0E00-\u0E7F]/,may:/[\u0E00-\u0E7F]/,shape:true,script:'Thai'}];
var FONT_DIR='/assets/fonts/',PF=[];/* PF: the fonts of the PDF being written, in priority order; empty = Helvetica only. */
function clean(s){return String(s==null?'':s).replace(/[\u00A0\u202F\u2009]/g,' ').replace(/[\u200E\u200F\u061C]/g,'').replace(/\u2212/g,'-').normalize('NFC')}
function winAnsi(cp){return cp<=255||PDFMAP[cp]!==undefined}
function needs(txt){var o={};Array.from(clean(txt)).forEach(function(ch){if(!winAnsi(ch.codePointAt(0))&&!/\s/.test(ch))o[ch]=1});return Object.keys(o)}
function rank(need){var out=[],langs=[L.locale].concat(navigator.languages||[navigator.language||'']);function add(f){if(f&&out.indexOf(f)<0)out.push(f)}
 function byLang(l){return FONTS.filter(function(f){return f.lang.test(l)})[0]}
 add(byLang(L.locale));FONTS.forEach(function(f){if(f.own&&need.some(function(ch){return f.own.test(ch)}))add(f)});langs.forEach(function(l){add(byLang(l))});
 if(!need.some(function(ch){return /[぀-ヿㇰ-ㇿ一-鿿ᄀ-ᇿ㄰-㆏가-힣ｦ-ﾟ]/.test(ch)}))add(FONTS.filter(function(f){return f.id==='LGC'})[0]);
 add(FONTS.filter(function(f){return f.id==='SC'})[0]);FONTS.forEach(add);return out}
/* Minimal HarfBuzz WASM bridge (MIT harfbuzzjs hb.wasm). Lazy-loaded only when a shape:true font (DEVA, THAI) is needed. */
var FONT_MS=12000,hbP=null,hbState='',hb=null;
function hbInit(buf){var mem,ex;
 function grow(sz){var b=mem.buffer.byteLength,p=Math.ceil((sz-b)/65536);if(p>0){try{mem.grow(p)}catch(e){return 0}}return 1}
 var imp={env:{_abort_js:function(){throw new Error('hb abort')},_emscripten_runtime_keepalive_clear:function(){},_setitimer_js:function(){return 0},emscripten_resize_heap:function(sz){return grow(sz>>>0)}},
  wasi_snapshot_preview1:{proc_exit:function(c){throw new Error('hb exit '+c)}}};
 return WebAssembly.instantiate(buf,imp).then(function(res){ex=res.instance.exports;mem=ex.memory;if(ex.__wasm_call_ctors)ex.__wasm_call_ctors();
  return {
   mkFont:function(ab){var u8=new Uint8Array(ab),ptr=ex.malloc(u8.length);if(!ptr)throw new Error('hb oom');new Uint8Array(mem.buffer).set(u8,ptr);
    var blob=ex.hb_blob_create(ptr,u8.length,1,0,0),face=ex.hb_face_create(blob,0),font=ex.hb_font_create(face);
    return {font:font,face:face,blob:blob,ptr:ptr}},
   shape:function(hf,text,script){if(!text)return [];var b=ex.hb_buffer_create(),u16=0,sp=0,i;
    try{u16=ex.malloc(text.length*2);if(!u16)throw new Error('hb oom');
     var h16=new Uint16Array(mem.buffer,u16,text.length);for(i=0;i<text.length;i++)h16[i]=text.charCodeAt(i);
     ex.hb_buffer_add_utf16(b,u16,text.length,0,text.length);ex.free(u16);u16=0;ex.hb_buffer_set_direction(b,4);
     if(script){sp=ex.malloc(5);if(sp){var s8=new Uint8Array(mem.buffer,sp,5);for(i=0;i<4;i++)s8[i]=script.charCodeAt(i);s8[4]=0;ex.hb_buffer_set_script(b,ex.hb_script_from_string(sp,4));ex.free(sp);sp=0}}
     else ex.hb_buffer_guess_segment_properties(b);
     ex.hb_shape(hf.font,b,0,0);
     var n=ex.hb_buffer_get_length(b),ip=ex.hb_buffer_get_glyph_infos(b,0),pp=ex.hb_buffer_get_glyph_positions(b,0),
      inf=new Uint32Array(mem.buffer,ip,n*5),pos=new Int32Array(mem.buffer,pp,n*5),out=[];
     for(i=0;i<n;i++)out.push({g:inf[i*5],cl:inf[i*5+2],ax:pos[i*5],ay:pos[i*5+1],dx:pos[i*5+2],dy:pos[i*5+3]});
     return out}
    finally{if(u16)ex.free(u16);if(sp)ex.free(sp);ex.hb_buffer_destroy(b)}}}})}
function loadHb(ms){if(hbState==='failed')return Promise.reject(new Error('hb failed'));
 if(!hbP){hbState='loading';var ac=typeof AbortController==='function'?new AbortController():null,tm=ac?setTimeout(function(){ac.abort()},ms||FONT_MS):0;
  hbP=fetch(FONT_DIR+'hb.wasm',ac?{signal:ac.signal}:{}).then(function(r){if(!r.ok)throw new Error('hb '+r.status);return r.arrayBuffer()})
   .then(function(b){clearTimeout(tm);return hbInit(b)}).then(function(h){hb=h;hbState='ok';return h})
   .catch(function(e){clearTimeout(tm);hb=null;hbState='failed';throw e})}return hbP}
/* Review round 1 (5 Dec 2026): one .catch() after the parse, so a 200 answer that is not a font (an HTML page, a cut file) also
   marks the font failed: then lost() names the letters. A fetch that stalls is aborted after FONT_MS, so the download never hangs.
   A failed font stays failed for this page view. */
function load(f,ms){if(f.state==='failed'||(f.shape&&hbState==='failed')){f.state='failed';return Promise.reject(new Error('font failed'))}
 if(!f.p){f.state='loading';var ac=typeof AbortController==='function'?new AbortController():null,tm=ac?setTimeout(function(){ac.abort()},ms||FONT_MS):0;
  var got=fetch(FONT_DIR+f.file,ac?{signal:ac.signal}:{}).then(function(r){if(!r.ok)throw new Error('font '+r.status);return r.arrayBuffer()});
  f.p=(f.shape?Promise.all([got,loadHb(ms)]):got.then(function(b){return [b,null]}))
   .then(function(pair){clearTimeout(tm);var F=ttf(pair[0]);if(f.shape){F.hbFont=pair[1].mkFont(pair[0]);F.script=f.script}f.font=F;f.state='ok';return F})
   .catch(function(e){clearTimeout(tm);f.font=null;f.state='failed';throw e})}return f.p}
/* Loads, in rank order, each font that can hold a letter that the fonts loaded so far lack. A failed font is skipped, never fatal.
   One deadline (FONT_MS) covers all fonts of one call: a stalled network must not cost 12 s for each of JP, KR, TC and SC (review round 1). */
function fontsFor(need){var end=Date.now()+FONT_MS;return rank(need).reduce(function(p,f){return p.then(function(got){var left=need.filter(function(ch){var cp=ch.codePointAt(0);return !got.some(function(F){return F.map.has(cp)})});
  if(!left.some(function(ch){return f.may.test(ch)}))return got;
  if(Date.now()>=end-200){if(!f.state)f.state='skipped';return got}/* out of time: its letters count as lost now; an edit tries it again */
  return load(f,end-Date.now()).then(function(F){return left.some(function(ch){return F.map.has(ch.codePointAt(0))})?got.concat([F]):got},function(){return got})})},Promise.resolve([]))}
function covered(ch){var cp=ch.codePointAt(0);return FONTS.some(function(f){return f.font?f.font.map.has(cp):f.state!=='failed'&&f.state!=='skipped'&&f.may.test(ch)})}
function untried(need){return need.some(function(ch){var cp=ch.codePointAt(0);return !FONTS.some(function(f){return f.font&&f.font.map.has(cp)})&&FONTS.some(function(f){return (!f.state||f.state==='skipped')&&f.may.test(ch)})})}
/* The TrueType tables that the PDF needs; cmap 4 and 12 give code point -> glyph. */
function ttf(buf){var v=new DataView(buf),n=v.getUint16(4),T={},i,s,cp;for(i=0;i<n;i++){var o=12+i*16;T[String.fromCharCode(v.getUint8(o),v.getUint8(o+1),v.getUint8(o+2),v.getUint8(o+3))]={o:v.getUint32(o+8),l:v.getUint32(o+12)}}
 ['head','hhea','hmtx','loca','glyf','maxp','cmap'].forEach(function(t){if(!T[t])throw new Error('font lacks '+t)});
 var h=T.head.o,upm=v.getUint16(h+18),longLoca=v.getInt16(h+50),ng=v.getUint16(T.maxp.o+4),nh=v.getUint16(T.hhea.o+34),adv=new Uint16Array(ng),loca=new Uint32Array(ng+1),map=new Map(),rev=new Map();
 for(i=0;i<ng;i++)adv[i]=v.getUint16(T.hmtx.o+4*Math.min(i,nh-1));
 for(i=0;i<=ng;i++)loca[i]=longLoca?v.getUint32(T.loca.o+4*i):v.getUint16(T.loca.o+2*i)*2;
 var c=T.cmap.o,best=0,fmt=0;for(i=0;i<v.getUint16(c+2);i++){var pid=v.getUint16(c+4+i*8),eid=v.getUint16(c+6+i*8),at=c+v.getUint32(c+8+i*8),f=v.getUint16(at);
  if((pid===0||pid===3&&(eid===1||eid===10))&&(f===4||f===12)&&f>fmt){best=at;fmt=f}}
 if(!fmt)throw new Error('font has no Unicode cmap');
 if(fmt===4){var seg=v.getUint16(best+6)/2,ends=best+14,starts=ends+seg*2+2,deltas=starts+seg*2,ros=deltas+seg*2;
  for(s=0;s<seg;s++){var e=v.getUint16(ends+2*s),st=v.getUint16(starts+2*s),dl=v.getInt16(deltas+2*s),ro=v.getUint16(ros+2*s);if(st===0xFFFF)continue;
   for(cp=st;cp<=e;cp++){var g=ro?v.getUint16(ros+2*s+ro+2*(cp-st)):cp;if(g)g=(g+dl)&0xFFFF;if(g&&!map.has(cp)){map.set(cp,g);if(!rev.has(g))rev.set(g,cp)}}}}
 else for(s=0;s<v.getUint32(best+12);s++){var q=best+16+s*12,sc=v.getUint32(q),ec=v.getUint32(q+4),sg=v.getUint32(q+8);for(cp=sc;cp<=ec;cp++){var g=sg+cp-sc;map.set(cp,g);if(!rev.has(g))rev.set(g,cp)}}
 var os=T['OS/2']?T['OS/2'].o:0,asc=v.getInt16(T.hhea.o+4),cap=os&&v.getUint16(os)>=2?v.getInt16(os+88):Math.round(asc*0.7);
 return {buf:buf,v:v,T:T,upm:upm,ng:ng,adv:adv,loca:loca,map:map,rev:rev,bbox:[v.getInt16(h+36),v.getInt16(h+38),v.getInt16(h+40),v.getInt16(h+42)],asc:asc,desc:v.getInt16(T.hhea.o+6),cap:cap}}
/* Arabic contextual shaping + UAX #9 bidi visual reordering for PDF lines (NIK-866, 2026-12-06). */
var AR={
 0x0621:[0xFE80],0x0622:[0xFE81,0xFE82],0x0623:[0xFE83,0xFE84],0x0624:[0xFE85,0xFE86],0x0625:[0xFE87,0xFE88],
 0x0626:[0xFE89,0xFE8A,0xFE8B,0xFE8C],0x0627:[0xFE8D,0xFE8E],0x0628:[0xFE8F,0xFE90,0xFE91,0xFE92],0x0629:[0xFE93,0xFE94],
 0x062A:[0xFE95,0xFE96,0xFE97,0xFE98],0x062B:[0xFE99,0xFE9A,0xFE9B,0xFE9C],0x062C:[0xFE9D,0xFE9E,0xFE9F,0xFEA0],
 0x062D:[0xFEA1,0xFEA2,0xFEA3,0xFEA4],0x062E:[0xFEA5,0xFEA6,0xFEA7,0xFEA8],0x062F:[0xFEA9,0xFEAA],0x0630:[0xFEAB,0xFEAC],
 0x0631:[0xFEAD,0xFEAE],0x0632:[0xFEAF,0xFEB0],0x0633:[0xFEB1,0xFEB2,0xFEB3,0xFEB4],0x0634:[0xFEB5,0xFEB6,0xFEB7,0xFEB8],
 0x0635:[0xFEB9,0xFEBA,0xFEBB,0xFEBC],0x0636:[0xFEBD,0xFEBE,0xFEBF,0xFEC0],0x0637:[0xFEC1,0xFEC2,0xFEC3,0xFEC4],
 0x0638:[0xFEC5,0xFEC6,0xFEC7,0xFEC8],0x0639:[0xFEC9,0xFECA,0xFECB,0xFECC],0x063A:[0xFECD,0xFECE,0xFECF,0xFED0],
 0x0640:[0x0640,0x0640,0x0640,0x0640],0x0641:[0xFED1,0xFED2,0xFED3,0xFED4],0x0642:[0xFED5,0xFED6,0xFED7,0xFED8],
 0x0643:[0xFED9,0xFEDA,0xFEDB,0xFEDC],0x0644:[0xFEDD,0xFEDE,0xFEDF,0xFEE0],0x0645:[0xFEE1,0xFEE2,0xFEE3,0xFEE4],
 0x0646:[0xFEE5,0xFEE6,0xFEE7,0xFEE8],0x0647:[0xFEE9,0xFEEA,0xFEEB,0xFEEC],0x0648:[0xFEED,0xFEEE],0x0649:[0xFEEF,0xFEF0],
 0x064A:[0xFEF1,0xFEF2,0xFEF3,0xFEF4]};
var LAM_ALEF={0x0622:[0xFEF5,0xFEF6],0x0623:[0xFEF7,0xFEF8],0x0625:[0xFEF9,0xFEFA],0x0627:[0xFEFB,0xFEFC]};
var MIRROR={0x28:0x29,0x29:0x28,0x5B:0x5D,0x5D:0x5B,0x7B:0x7D,0x7D:0x7B,0x3C:0x3E,0x3E:0x3C};
function arMark(cp){return (cp>=0x064B&&cp<=0x065F)||cp===0x0670}
function rtlChar(cp){return (cp>=0x0590&&cp<=0x05FF)||(cp>=0x0600&&cp<=0x065F)||(cp>=0x066E&&cp<=0x06FF)||(cp>=0x0750&&cp<=0x08FF)||(cp>=0xFB1D&&cp<=0xFDFF)||(cp>=0xFE70&&cp<=0xFEFF)}
function shape(s){var cs=Array.from(clean(s)),cps=cs.map(function(c){return c.codePointAt(0)}),out=[],i,p,q;
 if(!cps.some(function(c){return AR[c]}))return cs.map(function(c,k){return {cp:cps[k],src:c}});
 for(i=0;i<cs.length;i++){var cp=cps[i],e=AR[cp];if(!e){out.push({cp:cp,src:cs[i]});continue}
  p=i-1;while(p>=0&&arMark(cps[p]))p--;var prevL=p>=0&&AR[cps[p]]&&AR[cps[p]].length===4;
  q=i+1;while(q<cs.length&&arMark(cps[q]))q++;
  if(cp===0x0644&&q<cs.length&&LAM_ALEF[cps[q]]){var la=LAM_ALEF[cps[q]][prevL?1:0];out.push({cp:la,src:String.fromCharCode(la)});i=q;continue}
  var pj=e.length>=2&&prevL,nj=e.length===4&&q<cs.length&&AR[cps[q]]&&AR[cps[q]].length>=2;
  out.push({cp:e[(pj?1:0)+(nj?2:0)],src:cs[i]})}return out}
function bidi(items,baseRtl){if(!baseRtl&&!items.some(function(it){return rtlChar(it.cp)}))return items;
 var n=items.length,cls=new Array(n),lv=new Array(n),i,j;
 for(i=0;i<n;i++){var c=items[i].cp;
  if(rtlChar(c))cls[i]='R';else if(c>=0x30&&c<=0x39)cls[i]='EN';else if(c>=0x0660&&c<=0x0669)cls[i]='AN';
  else if(c===0x2B||c===0x2D)cls[i]='ES';else if(c===0x25||c===0x24||c===0x20AC||c===0xA3||c===0x20AA||c===0x20BA||c===0x066A)cls[i]='ET';
  else if(c===0x2C||c===0x2E||c===0x3A||c===0x2F||c===0x066B||c===0x066C)cls[i]='CS';
  else if(c<=0x2F||(c>=0x3B&&c<=0x40)||(c>=0x5B&&c<=0x60)||(c>=0x7B&&c<=0x7E)||(c>=0x2000&&c<=0x206F))cls[i]='N';
  else cls[i]='L'}
 /* W4/W5/W7: attach separators and terminators to numbers, and keep digits after Latin letters in the same LTR run (GT-77313). */
 for(i=1;i<n-1;i++){if((cls[i]==='ES'||cls[i]==='CS')&&cls[i-1]==='EN'&&cls[i+1]==='EN')cls[i]='EN';
  else if(cls[i]==='CS'&&cls[i-1]==='AN'&&cls[i+1]==='AN')cls[i]='AN'}
 for(i=0;i<n-1;i++){if(cls[i]==='ES'&&(cls[i+1]==='EN'||cls[i+1]==='AN')&&(i===0||cls[i-1]==='N'||cls[i-1]==='R'))cls[i]=cls[i+1]}
 for(i=0;i<n;i++){if(cls[i]!=='ET')continue;var s=i;while(i+1<n&&cls[i+1]==='ET')i++;
  if((s>0&&cls[s-1]==='EN')||(i+1<n&&cls[i+1]==='EN'))for(j=s;j<=i;j++)cls[j]='EN'}
 var lastStrong=baseRtl?'R':'L';for(i=0;i<n;i++){if(cls[i]==='L'||cls[i]==='R')lastStrong=cls[i];else if(cls[i]==='EN'&&lastStrong==='L')cls[i]='L'}
 for(i=0;i<n;i++){if(cls[i]==='ES'||cls[i]==='ET'||cls[i]==='CS')cls[i]='N'}
 /* N1/N2: neutrals between equal strong sides take that side (EN/AN act as R for neutrals), else the base direction. */
 var base=baseRtl?'R':'L';
 for(i=0;i<n;i++){if(cls[i]!=='N')continue;var st=i;while(i+1<n&&cls[i+1]==='N')i++;
  var Lside=st>0?(cls[st-1]==='L'?'L':'R'):base,Rside=i+1<n?(cls[i+1]==='L'?'L':'R'):base;
  var fill=Lside===Rside?Lside:base;for(j=st;j<=i;j++)cls[j]=fill}
 for(i=0;i<n;i++)lv[i]=baseRtl?(cls[i]==='R'?1:2):(cls[i]==='R'?1:0);
 var out=items.map(function(it,k){var m=(lv[k]&1)&&MIRROR[it.cp];return m?{cp:m,src:String.fromCharCode(m)}:it});
 function rev(a,b){while(a<b){var t=out[a];out[a]=out[b];out[b]=t;var tl=lv[a];lv[a]=lv[b];lv[b]=tl;a++;b--}}
 for(var level=2;level>=1;level--){for(i=0;i<n;i++){if(lv[i]<level)continue;var k=i;while(i+1<n&&lv[i+1]>=level)i++;rev(k,i)}}
 return out}
/* Face of one code point: the first loaded font that has it, else Helvetica for WinAnsi, else "?" in the first font. */
function faceOf(cp){for(var i=0;i<PF.length;i++)if(PF[i].map.has(cp))return i+1;return winAnsi(cp)||!PF.length?0:1}
function gidOf(F,cp){return F.map.get(cp)||F.map.get(63)||0}
function hex4(n){return ('000'+n.toString(16)).slice(-4)}
function u16hex(s){var o='FEFF',i;for(i=0;i<s.length;i++)o+=hex4(s.charCodeAt(i));return o}
function hasHb(){return PF.some(function(F){return !!F.hbFont})}
function splitRuns(items){var out=[];items.forEach(function(it){var cp=it.cp,r=out[out.length-1],f;
  if((cp===0x200C||cp===0x200D)&&r&&r.f&&PF[r.f-1].hbFont&&PF[r.f-1].map.has(cp))f=r.f;else f=faceOf(cp);
  if(r&&r.f===f){r.t+=it.src;r.it.push(it)}else out.push({f:f,t:it.src,it:[it]})});return out}
function safeText(F,t){var o='';Array.from(t).forEach(function(ch){o+=F.map.has(ch.codePointAt(0))?ch:'?'});return o}
function shapeRun(F,t){if(!F.sc)F.sc=new Map();var g=F.sc.get(t);if(!g){g=hb.shape(F.hbFont,t,F.script);F.sc.set(t,g)}return g}
function runW(r,sz,b){var w=0;if(!r.f){r.it.forEach(function(it){var c=it.src.normalize('NFD').charCodeAt(0);w+=((c>=32&&c<=126)?W[c-32]:556)*(b?1.06:1)});return w*sz/1000}
 var F=PF[r.f-1];if(F.hbFont){shapeRun(F,safeText(F,r.t)).forEach(function(gl){w+=gl.ax*1000/F.upm*(b?1.02:1)});return w*sz/1000}
 r.it.forEach(function(it){var c=F.map.has(it.cp)?it.cp:it.src.codePointAt(0);w+=F.adv[gidOf(F,c)]*1000/F.upm*(b?1.02:1)});return w*sz/1000}
function tw(s,sz,b){var w=0;if(hasHb()){splitRuns(shape(s)).forEach(function(r){w+=runW(r,sz,b)});return w}
 shape(s).forEach(function(it){var cp=it.cp,f=faceOf(cp);if(f){var F=PF[f-1],c=F.map.has(cp)?cp:it.src.codePointAt(0);w+=F.adv[gidOf(F,c)]*1000/F.upm*(b?1.02:1)}
  else{var c2=it.src.normalize('NFD').charCodeAt(0);w+=((c2>=32&&c2<=126)?W[c2-32]:556)*(b?1.06:1)}});return w*sz/1000}
function pe(s){var o='';Array.from(s).forEach(function(ch){var c=ch.codePointAt(0);if(PDFMAP[c]!==undefined)c=PDFMAP[c];else if(c>255)c=0x3F;ch=String.fromCharCode(c);if(ch==='('||ch===')'||ch==='\\')o+='\\'+ch;else o+=ch});return o}
/* Runs of one face. An embedded font is written as 4-hex-digit glyph ids, and each glyph remembers its base Unicode string for ToUnicode. */
function runs(s){var out=[];bidi(shape(s),L.dir==='rtl').forEach(function(it){var cp=it.cp,f=faceOf(cp),r=out[out.length-1],piece=it.src;
  if(f){var F=PF[f-1],c=F.map.has(cp)?cp:it.src.codePointAt(0),g=gidOf(F,c);F.used[g]=F.used[g]||(F.map.has(c)?it.src:'?');piece=hex4(g)}
  if(r&&r.f===f)r.s+=piece;else out.push({f:f,s:piece})});return out}
/* Word- and grapheme-aware wrap: keeps Devanagari/Thai combining marks attached to their base clusters and breaks Thai/CJK cleanly. */
var SEG_W=null,SEG_G=null;try{if(typeof Intl!=='undefined'&&Intl.Segmenter){SEG_W=new Intl.Segmenter(L.locale,{granularity:'word'});SEG_G=new Intl.Segmenter(L.locale,{granularity:'grapheme'})}}catch(e){}
function segs(s,seg){if(seg)return Array.from(seg.segment(s),function(x){return x.segment});
 var o=[];Array.from(s).forEach(function(ch){if(/\p{M}/u.test(ch)&&o.length)o[o.length-1]+=ch;else o.push(ch)});return o}
function breakLong(w,sz,max){var units=segs(w,SEG_W),out=[],cur='';if(units.length<=1)units=segs(w,SEG_G);
 units.forEach(function(u){if(tw(u,sz)>max&&segs(u,SEG_G).length>1){if(cur){out.push(cur);cur=''}
   segs(u,SEG_G).forEach(function(g){if(cur&&tw(cur+g,sz)>max){out.push(cur);cur=g}else cur+=g});return}
  if(cur&&tw(cur+u,sz)>max){out.push(cur);cur=u}else cur+=u});if(cur)out.push(cur);return out}
function wrap(s,sz,max){var out=[],line='';clean(s).split(/\s+/).forEach(function(w){if(!w)return;
  if(tw(w,sz)>max&&segs(w,SEG_G).length>1){var parts=breakLong(w,sz,max);if(line){out.push(line);line=''}parts.slice(0,-1).forEach(function(p){out.push(p)});w=parts[parts.length-1]}
  var t=line?line+' '+w:w;if(tw(t,sz)>max&&line){out.push(line);line=w}else line=t});if(line)out.push(line);return out.length?out:['']}
/* Every string that the PDF writes: the fonts it needs and the pdf_lost warning both read this. */
function docText(d){return [d.title,d.toLabel,d.accept,U.desc,U.qty,U.unit,U.price,U.amount].concat(d.from,d.to,d.notes).concat(d.meta.map(function(m){return m[0]+' '+m[1]})).concat(d.tot.map(function(x){return x[0]+' '+x[1]}))
 .concat(d.sections.map(function(x){return x[0]+' '+x[1]})).concat(d.rows.map(function(r){return [r.d,r.q,r.u,r.r,r.a].join(' ')})).join(' ')}
function bytes(s){var u=new Uint8Array(s.length);for(var k=0;k<s.length;k++)u[k]=s.charCodeAt(k)&255;return u}
function deflate(u){if(typeof CompressionStream!=='function')return Promise.resolve(null);
 return new Response(new Blob([u]).stream().pipeThrough(new CompressionStream('deflate'))).arrayBuffer().then(function(b){return new Uint8Array(b)},function(){return null})}
/* The font file with only the glyphs used: glyph ids stay (CIDToGIDMap Identity), unused glyphs become empty. Composite parts are kept. */
function subsetFont(F){var keep={},v=F.v,G=F.T.glyf.o;function add(g){if(keep[g]||g>=F.ng)return;keep[g]=1;var o=G+F.loca[g];if(F.loca[g+1]>F.loca[g]&&v.getInt16(o)<0){var p=o+10,fl;
  do{fl=v.getUint16(p);add(v.getUint16(p+2));p+=4+(fl&1?4:2)+(fl&8?2:fl&0x40?4:fl&0x80?8:0)}while(fl&0x20)}}
 add(0);Object.keys(F.used).forEach(function(g){add(+g)});
 var size=0,g;for(g=0;g<F.ng;g++)if(keep[g])size+=(F.loca[g+1]-F.loca[g]+3)&~3;
 var glyf=new Uint8Array(size),loca=new Uint8Array(4*(F.ng+1)),lv=new DataView(loca.buffer),src=new Uint8Array(F.buf),off=0;
 for(g=0;g<F.ng;g++){lv.setUint32(4*g,off);if(keep[g]){glyf.set(src.subarray(G+F.loca[g],G+F.loca[g+1]),off);off+=(F.loca[g+1]-F.loca[g]+3)&~3}}lv.setUint32(4*F.ng,off);
 var t={glyf:glyf,loca:loca};['head','hhea','hmtx','maxp','cvt ','fpgm','prep'].forEach(function(n){if(F.T[n])t[n]=src.slice(F.T[n].o,F.T[n].o+F.T[n].l)});
 var hv=new DataView(t.head.buffer);hv.setUint32(8,0);hv.setInt16(50,1);
 var tags=Object.keys(t).sort(),n=tags.length,len=12+16*n;tags.forEach(function(k){len+=(t[k].length+3)&~3});
 var out=new Uint8Array(len),ov=new DataView(out.buffer),es=Math.floor(Math.log2(n)),sr=16<<es,at=12+16*n;
 ov.setUint32(0,0x00010000);ov.setUint16(4,n);ov.setUint16(6,sr);ov.setUint16(8,es);ov.setUint16(10,n*16-sr);
 tags.forEach(function(k,i){var d=t[k],sum=0,r=12+16*i;for(var j=0;j<d.length;j+=4)sum=(sum+(((d[j]<<24)|((d[j+1]||0)<<16)|((d[j+2]||0)<<8)|(d[j+3]||0))>>>0))>>>0;
  for(j=0;j<4;j++)out[r+j]=k.charCodeAt(j);ov.setUint32(r+4,sum);ov.setUint32(r+8,at);ov.setUint32(r+12,d.length);out.set(d,at);at+=(d.length+3)&~3});return out}
function toUnicode(F){var e=Object.keys(F.used).map(Number).sort(function(a,b){return a-b}),body='';function hex(n,l){return ('0000'+n.toString(16)).slice(-l)}
 function u16(s){var h='';for(var j=0;j<s.length;j++)h+=hex(s.charCodeAt(j),4);return h}
 for(var i=0;i<e.length;i+=100){var part=e.slice(i,i+100);body+=part.length+' beginbfchar\n'+part.map(function(g){return '<'+hex(g,4)+'> <'+u16(F.used[g])+'>'}).join('\n')+'\nendbfchar\n'}
 return '/CIDInit /ProcSet findresource begin\n12 dict begin\nbegincmap\n/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def\n/CMapName /Adobe-Identity-UCS def\n/CMapType 2 def\n1 begincodespacerange\n<0000> <FFFF>\nendcodespacerange\n'+body+'endcmap\nCMapName currentdict /CMap defineresource pop\nend\nend\n'}
function widths(F){var e=Object.keys(F.used).map(Number).sort(function(a,b){return a-b}).concat([0]).filter(function(g,i,a){return a.indexOf(g)===i}).sort(function(a,b){return a-b}),out='',run=null;
 e.forEach(function(g){var w=Math.round(F.adv[g]*1000/F.upm);if(run&&g===run.last+1){run.w.push(w);run.last=g}else{if(run)out+=run.first+' ['+run.w.join(' ')+'] ';run={first:g,last:g,w:[w]}}});
 return '['+out+(run?run.first+' ['+run.w.join(' ')+']':'')+']'}
/* fonts = loaded registry fonts (fontsFor). With none, the file is the old Helvetica PDF and is returned at once (no await: the click stays a user gesture). */
function pdf(d,fonts){PF=(fonts||[]).map(function(F){F.used={};F.sc=new Map();return F});var PW=L.page[0],PH=L.page[1],M=50,pages=[],c='',y=PH-M,fill='0 0 0',rtl=L.dir==='rtl';
 function color(r,g,b){fill=r+' '+g+' '+b;c+=fill+' rg\n'}
 function T(s,x,yy,sz,b,right){if(rtl){x=PW-x;right=!right}if(right)x-=tw(s,sz,b);
  if(!hasHb()){var o='BT '+x.toFixed(2)+' '+yy.toFixed(2)+' Td ';
   runs(s).forEach(function(r){if(!r.f)o+='/'+(b?'F2':'F1')+' '+sz+' Tf '+(PF.length?'0 Tr ':'')+'('+pe(r.s)+') Tj ';else o+='/U'+r.f+' '+sz+' Tf '+(b?fill+' RG '+(sz*0.035).toFixed(2)+' w 2 Tr ':'0 Tr ')+'<'+r.s+'> Tj '});c+=o+'ET\n';return}
  var rs=splitRuns(bidi(shape(s),rtl)),curX=x,o='BT ';
  rs.forEach(function(r){var F=r.f?PF[r.f-1]:null;
   if(!r.f){o+='1 0 0 1 '+curX.toFixed(2)+' '+yy.toFixed(2)+' Tm /'+(b?'F2':'F1')+' '+sz+' Tf 0 Tr ('+pe(r.t)+') Tj '}
   else if(F.hbFont){var st=safeText(F,r.t),gs=shapeRun(F,st),cx=0,cy=0,px=null,py=null,batch='';
    function fl(){if(batch){o+='<'+batch+'> Tj ';batch=''}}
    o+='/Span << /ActualText <'+u16hex(st)+'> >> BDC /U'+r.f+' '+sz+' Tf '+(b?fill+' RG '+(sz*0.035).toFixed(2)+' w 2 Tr ':'0 Tr ');
    gs.forEach(function(gl){var g=gl.g;if(!F.used[g])F.used[g]=String.fromCodePoint(F.rev.get(g)||st.codePointAt(gl.cl)||0xFFFD);
     var gx=curX+(cx+gl.dx)*sz/F.upm,gy=yy+(cy+gl.dy)*sz/F.upm,wp=Math.round(F.adv[g]*1000/F.upm)*sz/1000;
     if(px===null||Math.abs(gx-px)>0.01||Math.abs(gy-py)>0.01){fl();o+='1 0 0 1 '+gx.toFixed(2)+' '+gy.toFixed(2)+' Tm ';px=gx;py=gy}
     batch+=hex4(g);px+=wp;cx+=gl.ax;cy+=gl.ay});
    fl();o+='EMC '}
   else{var hex='';r.it.forEach(function(it){var c=F.map.has(it.cp)?it.cp:it.src.codePointAt(0),g=gidOf(F,c);F.used[g]=F.used[g]||(F.map.has(c)?it.src:'?');hex+=hex4(g)});
    o+='1 0 0 1 '+curX.toFixed(2)+' '+yy.toFixed(2)+' Tm /U'+r.f+' '+sz+' Tf '+(b?fill+' RG '+(sz*0.035).toFixed(2)+' w 2 Tr ':'0 Tr ')+'<'+hex+'> Tj '}
   curX+=runW(r,sz,b)});c+=o+'ET\n'}
 function LN(x1,yy,x2,g){c+=(g||0.82)+' G 0.6 w '+x1+' '+yy.toFixed(2)+' m '+x2+' '+yy.toFixed(2)+' l S\n'}
 function next(){pages.push(c);c='';y=PH-M}
 function need(h){if(y-h<M+10)next()}
 var R=PW-M,cQ=R-205,cU=R-195,cP=R-70,cA=R,dW=cQ-M-34;
 color(0.043,0.071,0.125);wrap(d.from[0]||'',14,R-M-160).forEach(function(l,i){T(l,M,y-i*16,14,1)});T(d.title,R,y,20,1,1);y-=16*wrap(d.from[0]||'',14,R-M-160).length;
 d.from.slice(1).forEach(function(l){wrap(l,9,R-M-160).forEach(function(w){T(w,M,y,9);y-=12})});y=Math.min(y,PH-M-30)-14;
 var top=y;T(d.toLabel,M,y,8,1);y-=13;d.to.forEach(function(l){wrap(l,10,R-M-230).forEach(function(w){T(w,M,y,10);y-=13})});
 var my=top;d.meta.forEach(function(m){T(m[0],R-110,my,9,1,1);wrap(m[1],9,105).forEach(function(w){T(w,R,my,9,0,1);my-=11});my-=2});y=Math.min(y,my)-14;
 function head(){c+='0.929 0.957 1 rg '+M+' '+(y-5).toFixed(2)+' '+(R-M)+' 18 re f\n';color(0.043,0.071,0.125);T(U.desc,M+4,y,8.5,1);T(U.qty,cQ,y,8.5,1,1);T(U.unit,cU,y,8.5,1);T(U.price,cP,y,8.5,1,1);T(U.amount,cA-4,y,8.5,1,1);y-=18}
 head();d.rows.forEach(function(r){var ls=wrap(r.d,9.5,dW);need(Math.min(ls.length,3)*12+8);if(y===PH-M)head();T(ls[0],M+4,y,9.5);T(r.q,cQ,y,9.5,0,1);T(r.u,cU,y,9.5);T(r.r,cP,y,9.5,0,1);T(r.a,cA-4,y,9.5,0,1);ls.slice(1).forEach(function(l){y-=12;if(y<M+10){next();y-=12}T(l,M+4,y,9.5)});y-=7;LN(M,y,R);y-=11});
 y-=4;need(d.tot.length*16+10);d.tot.forEach(function(x){T(x[0],R-110,y,x[2]?11:9.5,x[2],1);T(x[1],R-4,y,x[2]?11:9.5,x[2],1);y-=x[2]?18:14});y-=6;
 /* need() per line: a long text flows over as many pages as it takes. A block check lost the text after one page (review, 9 Nov 2026). */
 function para(s){wrap(s,8.5,R-M).forEach(function(l){need(11);T(l,M,y,8.5);y-=11});y-=5}
 d.sections.forEach(function(x){need(22);T(x[0],M,y,8.5,1);y-=11;para(x[1])});
 d.notes.forEach(para);
 if(d.accept){need(30);y-=12;T(d.accept,M,y,9.5);y-=12}
 pages.push(c);
 var objs=[],n=pages.length,kids=[],fontRes='/F1 3 0 R /F2 4 0 R';for(var i=0;i<n;i++)kids.push((5+i*2)+' 0 R');
 objs[1]='<< /Type /Catalog /Pages 2 0 R >>';objs[2]='<< /Type /Pages /Kids ['+kids.join(' ')+'] /Count '+n+' >>';
 objs[3]='<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>';objs[4]='<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>';
 var streams=[];/* [object number, dict without Length, bytes, compress] for the embedded fonts */
 PF.forEach(function(F,i){var k=5+n*2+i*5,tag=Object.keys(F.used).reduce(function(h,g){return (h*31+(+g))%308915776},F.ng),name='',j;
  for(j=0;j<6;j++){name+=String.fromCharCode(65+tag%26);tag=Math.floor(tag/26)}name+='+'+FONTS.filter(function(f){return f.font===F})[0].file.replace(/\.ttf$/,'');
  fontRes+=' /U'+(i+1)+' '+k+' 0 R';
  objs[k]='<< /Type /Font /Subtype /Type0 /BaseFont /'+name+' /Encoding /Identity-H /DescendantFonts ['+(k+1)+' 0 R] /ToUnicode '+(k+4)+' 0 R >>';
  objs[k+1]='<< /Type /Font /Subtype /CIDFontType2 /BaseFont /'+name+' /CIDSystemInfo << /Registry (Adobe) /Ordering (Identity) /Supplement 0 >> /FontDescriptor '+(k+2)+' 0 R /DW 1000 /W '+widths(F)+' /CIDToGIDMap /Identity >>';
  objs[k+2]='<< /Type /FontDescriptor /FontName /'+name+' /Flags 4 /FontBBox ['+F.bbox.join(' ')+'] /ItalicAngle 0 /Ascent '+F.asc+' /Descent '+F.desc+' /CapHeight '+F.cap+' /StemV 80 /FontFile2 '+(k+3)+' 0 R >>';
  var file=subsetFont(F);streams.push([k+3,'/Length1 '+file.length,file]);streams.push([k+4,'',bytes(toUnicode(F))])});
 pages.forEach(function(p,i){objs[5+i*2]='<< /Type /Page /Parent 2 0 R /MediaBox [0 0 '+PW+' '+PH+'] /Resources << /Font << '+fontRes+' >> >> /Contents '+(6+i*2)+' 0 R >>';objs[6+i*2]='<< /Length '+p.length+' >>\nstream\n'+p+'endstream'});
 function assemble(){var parts=[],len=0,xref=[0];function put(x){var u=typeof x==='string'?bytes(x):x;parts.push(u);len+=u.length}
  put('%PDF-1.4\n%\xE2\xE3\xCF\xD3\n');for(var k=1;k<objs.length;k++){xref[k]=len;put(k+' 0 obj\n');if(typeof objs[k]==='string')put(objs[k]);else{put('<< '+objs[k][0]+' /Length '+objs[k][1].length+' >>\nstream\n');put(objs[k][1]);put('\nendstream')}put('\nendobj\n')}
  var xr=len,t='xref\n0 '+objs.length+'\n0000000000 65535 f \n';for(k=1;k<objs.length;k++)t+=('0000000000'+xref[k]).slice(-10)+' 00000 n \n';
  put(t+'trailer\n<< /Size '+objs.length+' /Root 1 0 R >>\nstartxref\n'+xr+'\n%%EOF\n');return new Blob(parts,{type:'application/pdf'})}
 if(!streams.length)return assemble();
 return Promise.all(streams.map(function(st){return deflate(st[2]).then(function(z){objs[st[0]]=z?[st[1]+' /Filter /FlateDecode',z]:[st[1],st[2]]})})).then(assemble)}
/* Blob now (Helvetica only) or a Promise of a Blob (fonts first). A broken font file falls back to Helvetica: never a broken download. */
function makePdf(d){var need=needs(docText(d));if(!need.length)return pdf(d,[]);
 return fontsFor(need).then(function(fs){return fs.length?pdf(d,fs):pdf(d,[])}).catch(function(){FONTS.forEach(function(f){if(f.font&&PF.indexOf(f.font)>=0){f.font=null;f.state='failed'}});return pdf(d,[])})
  .then(function(b){render();return b})}

/* ---------- ZIP (stored) for Word and Excel ---------- */
var CRC=(function(){var t=[];for(var n=0;n<256;n++){var c=n;for(var k=0;k<8;k++)c=c&1?0xEDB88320^(c>>>1):c>>>1;t[n]=c>>>0}return t})();
function crc(b){var c=0xFFFFFFFF;for(var i=0;i<b.length;i++)c=CRC[(c^b[i])&255]^(c>>>8);return (c^0xFFFFFFFF)>>>0}
function zip(files){var enc=new TextEncoder(),chunks=[],cd=[],off=0;function h(a,v,l){for(var i=0;i<l;i++)a.push((v>>>(8*i))&255)}
 Object.keys(files).forEach(function(name){var nb=enc.encode(name),db=enc.encode(files[name]),cr=crc(db),a=[];h(a,0x04034b50,4);h(a,20,2);h(a,0x0800,2);h(a,0,2);h(a,0,2);h(a,0x21,2);h(a,cr,4);h(a,db.length,4);h(a,db.length,4);h(a,nb.length,2);h(a,0,2);
  var b=[];h(b,0x02014b50,4);h(b,20,2);h(b,20,2);h(b,0x0800,2);h(b,0,2);h(b,0,2);h(b,0x21,2);h(b,cr,4);h(b,db.length,4);h(b,db.length,4);h(b,nb.length,2);h(b,0,2);h(b,0,2);h(b,0,2);h(b,0,2);h(b,0,4);h(b,off,4);
  chunks.push(new Uint8Array(a),nb,db);cd.push(new Uint8Array(b),nb);off+=a.length+nb.length+db.length});
 var cs=cd.reduce(function(s,x){return s+x.length},0),e=[];h(e,0x06054b50,4);h(e,0,2);h(e,0,2);h(e,Object.keys(files).length,2);h(e,Object.keys(files).length,2);h(e,cs,4);h(e,off,4);h(e,0,2);
 return chunks.concat(cd,[new Uint8Array(e)])}
/* XML 1.0 forbids control characters; one pasted U+000B made the Word and Excel files unreadable (review, 9 Nov 2026). */
function x(s){return esc(s).replace(/[\u0000-\u0008\u000B\u000C\u000E-\u001F\uFFFE\uFFFF]/g,' ').replace(/'/g,'&apos;')}
/* Excel number formats follow the minor unit: #,##0.00 for cents, #,##0 for yen and won (unit price of yen: whole yen shown, full value kept). */
var XF=DEC?'#,##0.'+'0'.repeat(DEC):'#,##0';
var XH='<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',RELS='http://schemas.openxmlformats.org/package/2006/relationships';
function docx(d){var rtl=L.dir==='rtl',endAl=rtl?'left':'right';function P(t,b,sz,al){return '<w:p><w:pPr>'+(rtl?'<w:bidi/>':'')+(al?'<w:jc w:val="'+al+'"/>':'')+'</w:pPr><w:r><w:rPr>'+(b?'<w:b/>'+(rtl?'<w:bCs/>':''):'')+(sz?'<w:sz w:val="'+sz+'"/>'+(rtl?'<w:szCs w:val="'+sz+'"/>':''):'')+(rtl?'<w:rtl/>':'')+'</w:rPr><w:t xml:space="preserve">'+x(t)+'</w:t></w:r></w:p>'}
 function Cell(t,w,b,al){return '<w:tc><w:tcPr><w:tcW w:w="'+w+'" w:type="dxa"/></w:tcPr>'+P(t,b,18,al)+'</w:tc>'}
 var ws=[4300,800,900,1500,1500],bd='<w:tblBorders>'+['top','left','bottom','right','insideH','insideV'].map(function(s){return '<w:'+s+' w:val="single" w:sz="4" w:space="0" w:color="BFC9D9"/>'}).join('')+'</w:tblBorders>';
 var tb='<w:tbl><w:tblPr>'+(rtl?'<w:bidiVisual/>':'')+'<w:tblW w:w="9000" w:type="dxa"/>'+bd+'</w:tblPr><w:tblGrid>'+ws.map(function(w){return '<w:gridCol w:w="'+w+'"/>'}).join('')+'</w:tblGrid><w:tr>'+[U.desc,U.qty,U.unit,U.price,U.amount].map(function(t,i){return Cell(t,ws[i],1)}).join('')+'</w:tr>'+d.rows.map(function(r){return '<w:tr>'+Cell(r.d,ws[0])+Cell(r.q,ws[1],0,endAl)+Cell(r.u,ws[2])+Cell(r.r,ws[3],0,endAl)+Cell(r.a,ws[4],0,endAl)+'</w:tr>'}).join('')+'</w:tbl>';
 var body=P(d.title,1,36)+d.from.map(function(l,i){return P(l,!i)}).join('')+P('')+P(d.toLabel,1)+d.to.map(function(l){return P(l)}).join('')+P('')+d.meta.map(function(m){return P(m[0]+': '+m[1])}).join('')+P('')+tb+P('')+d.tot.map(function(t){return P(t[0]+': '+t[1],t[2],0,endAl)}).join('')+P('')+d.sections.map(function(s){return P(s[0],1,17)+P(s[1],0,17)}).join('')+d.notes.map(function(n){return P(n,0,17)}).join('')+(d.accept?P('')+P(d.accept):'');
 return zip({'[Content_Types].xml':XH+'<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>',
 '_rels/.rels':XH+'<Relationships xmlns="'+RELS+'"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>',
 'word/document.xml':XH+'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'+body+'<w:sectPr><w:pgSz w:w="'+L.page[0]*20+'" w:h="'+L.page[1]*20+'"/><w:pgMar w:top="1134" w:right="1134" w:bottom="1134" w:left="1134" w:header="567" w:footer="567" w:gutter="0"/></w:sectPr></w:body></w:document>'})}
/* Formula cells carry a cached value: iPhone Quick Look and other previews show only the cache and do not calculate. */
function xlsx(d,s){var out=[],n=0;function sc(col,t,st){return '<c r="'+col+n+'" t="inlineStr"'+(st?' s="'+st+'"':'')+'><is><t xml:space="preserve">'+x(t)+'</t></is></c>'}function nc(col,v,st){return '<c r="'+col+n+'" s="'+(st||2)+'"><v>'+v+'</v></c>'}function fc(col,f,v,st){return '<c r="'+col+n+'" s="'+(st||2)+'"><f>'+f+'</f><v>'+v+'</v></c>'}
 function add(cs){n++;out.push('<row r="'+n+'">'+cs()+'</row>')}var t=d.t,m=mode(s),taxPart=!m&&C.taxBase&&s.taxOn==='parts',rate=m?m.rate:parseNum(s.rate);
 add(function(){return sc('A',d.title,1)});d.from.forEach(function(l){add(function(){return sc('A',l)})});add(function(){return ''});add(function(){return sc('A',d.toLabel,1)});d.to.forEach(function(l){add(function(){return sc('A',l)})});add(function(){return ''});d.meta.forEach(function(q){add(function(){return sc('A',q[0],1)+sc('B',q[1])})});add(function(){return ''});
 add(function(){return sc('A',U.desc,1)+sc('B',U.qty,1)+sc('C',U.unit,1)+sc('D',U.price,1)+sc('E',U.amount,1)+sc('F',U.taxed,1)});var first=n+1;
 var rs=d.rows.slice();while(rs.length<12)rs.push({d:'',qn:'',u:'',rn:'',k:'M'});rs.forEach(function(r){add(function(){var v=r.qn===''?0:cents(r.qn*r.rn);return sc('A',r.d)+(r.qn===''?'':nc('B',r.qn))+sc('C',r.u)+(r.rn===''?'':nc('D',r.rn,5))+fc('E','ROUND(B'+n+'*D'+n+','+DEC+')',v)+nc('F',(taxPart&&r.k==='L')?0:1,4)})});var last=n;
 add(function(){return ''});add(function(){return sc('D',U.net,1)+fc('E','SUM(E'+first+':E'+last+')',t.net)});var net=n;
 add(function(){return sc('D',U.taxLine+' %',1)+nc('E',rate,5)});var rt=n;
 add(function(){return sc('D',U.taxLine,1)+fc('E','ROUND(SUMPRODUCT(E'+first+':E'+last+',F'+first+':F'+last+')*E'+rt+'/100,'+DEC+')',t.tax)});var tx=n;
 add(function(){return sc('D',d.tot.filter(function(q){return q[2]})[0][0],1)+fc('E','E'+net+'+E'+tx,t.gross,3)});var gr=n;
 if(C.kind==='estimate'){if(parseNum(s.depositPct)){add(function(){return sc('D',U.deposit_line+' %',1)+nc('E',parseNum(s.depositPct))});var dp=n;add(function(){return sc('D',U.deposit_line,1)+fc('E','ROUND(E'+gr+'*E'+dp+'/100,'+DEC+')',t.deposit)})}}
 else if(t.paid){add(function(){return sc('D',U.paid_line,1)+nc('E',t.paid)});var pd=n;add(function(){return sc('D',U.balance_line,1)+fc('E','E'+gr+'-E'+pd,t.balance,3)})}
 add(function(){return ''});d.sections.forEach(function(q){add(function(){return sc('A',q[0],1)});add(function(){return sc('A',q[1])})});d.notes.forEach(function(l){add(function(){return sc('A',l)})});if(d.accept){add(function(){return sc('A',d.accept)})}
 return zip({'[Content_Types].xml':XH+'<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/><Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/></Types>',
 '_rels/.rels':XH+'<Relationships xmlns="'+RELS+'"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>',
 'xl/workbook.xml':XH+'<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="'+x(d.title.slice(0,30))+'" sheetId="1" r:id="rId1"/></sheets><calcPr fullCalcOnLoad="1"/></workbook>',
 'xl/_rels/workbook.xml.rels':XH+'<Relationships xmlns="'+RELS+'"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/><Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/></Relationships>',
 'xl/styles.xml':XH+'<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><numFmts count="2"><numFmt numFmtId="164" formatCode="'+XF+'"/><numFmt numFmtId="165" formatCode="'+XF+(DEC?'##':'')+'"/></numFmts><fonts count="2"><font><sz val="11"/><name val="Calibri"/></font><font><b/><sz val="11"/><name val="Calibri"/></font></fonts><fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills><borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders><cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs><cellXfs count="6"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/><xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/><xf numFmtId="164" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/><xf numFmtId="164" fontId="1" fillId="0" borderId="0" xfId="0" applyNumberFormat="1" applyFont="1"/><xf numFmtId="1" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/><xf numFmtId="165" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/></cellXfs><cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>',
 'xl/worksheets/sheet1.xml':XH+'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'+(L.dir==='rtl'?'<sheetViews><sheetView rightToLeft="1" workbookViewId="0"/></sheetViews>':'')+'<cols><col min="1" max="1" width="48" customWidth="1"/><col min="2" max="3" width="10" customWidth="1"/><col min="4" max="5" width="14" customWidth="1"/><col min="6" max="6" width="8" customWidth="1"/></cols><sheetData>'+out.join('')+'</sheetData></worksheet>'})}

/* ---------- downloads ---------- */
function track(name,params){if(typeof gtag==='function')gtag('event',name,params)}
/* tool_used (NIK-634): the first edit or download on this page view; ga.js sends it once. */
function used(action,format){if(typeof window.trackToolUsed==='function')window.trackToolUsed(action,format)}
['input','change'].forEach(function(t){document.addEventListener(t,function(e){if(e.target&&e.target.closest&&e.target.closest('[data-f],[data-i]')){touched=true;used('edit')}},true)});
function save(blob,name){var a=document.createElement('a');a.href=URL.createObjectURL(blob);a.download=name;document.body.appendChild(a);a.click();a.remove();setTimeout(function(){URL.revokeObjectURL(a.href)},2000)}
function dl(kind,src){var s=src||S,d=src?blankDoc(src):doc(s),base=C.slug+(src?'-blank':'-'+String(s.no||'draft').replace(/[^\w-]+/g,'-'));
 /* Only the file type and page go to GA4, for the weekly download count. Never a form value. */
 track('tool_download',{file_format:kind,blank:!!src,tool_page:location.pathname});
 used('download',kind);
 /* The PDF waits for its fonts only when the text needs one (makePdf); Word and Excel use the reader's fonts. */
 if(kind==='pdf'){var f=makePdf(d);if(f instanceof Blob)save(f,base+'.pdf');else f.then(function(b){save(b,base+'.pdf')})}
 if(kind==='docx')save(new Blob(docx(d),{type:'application/vnd.openxmlformats-officedocument.wordprocessingml.document'}),base+'.docx');
 if(kind==='xlsx')save(new Blob(xlsx(d,s),{type:'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'}),base+'.xlsx')}
$$('[data-dl]').forEach(function(b){b.addEventListener('click',function(){dl(b.getAttribute('data-dl'),b.hasAttribute('data-blank')?blank():null)})});
$('#add-row').addEventListener('click',function(){used('edit');addItem('',1,'','',C.split?'M':'L')});
$$('[data-add]').forEach(function(b){b.addEventListener('click',function(){var v=JSON.parse(b.getAttribute('data-add'));addItem(v[0],v[1],v[2],v[3],v[4])})});
$('#clear').addEventListener('click',function(){S=blank();bind();rows();render()});
/* click_web_app, click_app_store and click_outbound are sent by ga.js for every page (NIK-634). */
bind();rows();render();
window.__invoice={state:function(){return S},totals:function(){return totals(S)},parse:parseNum};
})();
