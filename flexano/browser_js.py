"""Was im Browser auf der Seite selbst läuft: Bedienelemente finden, benennen, Formulare lesen, Cookie-Hinweise ablehnen.

Alles hier liest auch „Schatten“-Bereiche moderner Seiten. Aufgerufen wird es aus browser.py, einmal je Rahmen.
"""
from __future__ import annotations

_HILFE = r"""
const zu = s => (s || '').trim().replace(/\s+/g, ' ');
const alle = (w, aus = []) => { for (const e of w.querySelectorAll('*')) { aus.push(e); if (e.shadowRoot) alle(e.shadowRoot, aus); } return aus; };
const da = e => {
  const r = e.getBoundingClientRect();
  if (r.width < 2 || r.height < 2) return false;
  if (e.checkVisibility) return e.checkVisibility({opacityProperty: true, visibilityProperty: true, checkOpacity: true, checkVisibilityCSS: true});
  const s = getComputedStyle(e); return s.visibility !== 'hidden' && s.opacity !== '0';
};
const art = e => (e.getAttribute('type') || '').toLowerCase();
const feld = e => /^(INPUT|SELECT|TEXTAREA)$/.test(e.tagName) && !/^(submit|button|reset|image)$/.test(art(e));
const frei = e => e.isContentEditable && e.hasAttribute('contenteditable');
const geheim = e => art(e) === 'password' || /cc-|one-time-code/.test(e.getAttribute('autocomplete') || '');
const wert = e => frei(e) ? e.innerText : !feld(e) ? '' : geheim(e) ? (e.value ? '•••' : '') : e.tagName === 'SELECT' ? zu(e.selectedOptions[0] && e.selectedOptions[0].text)
  : /^(checkbox|radio)$/.test(art(e)) ? (e.checked ? '✓' : '') : art(e) === 'file' ? [...(e.files || [])].map(f => f.name).join(', ') : (e.value || '');
const name = e => {
  const w = e.getRootNode(), ids = (e.getAttribute('aria-labelledby') || '').split(/\s+/).map(i => i && w.getElementById ? w.getElementById(i) : null).filter(Boolean).map(x => x.innerText).join(' ');
  const schild = feld(e) && e.labels ? [...e.labels].map(x => x.innerText).join(' ') : '';
  const bild = e.querySelector ? e.querySelector('img[alt],svg[aria-label],svg title,[title]') : null;
  return (zu(e.getAttribute('aria-label')) || zu(ids) || zu(schild) || (feld(e) || frei(e) ? '' : zu(e.innerText)) || (!feld(e) && e.tagName === 'INPUT' ? zu(e.value) : '')
    || zu(e.getAttribute('placeholder')) || zu(e.getAttribute('data-placeholder')) || zu(e.getAttribute('title')) || zu(e.getAttribute('alt'))
    || (bild ? zu(bild.getAttribute('alt') || bild.getAttribute('aria-label') || bild.getAttribute('title') || bild.textContent) : '') || zu(e.getAttribute('name'))).slice(0, 80);
};
const wink = e => zu([e.id, typeof e.className === 'string' ? e.className : '', e.getAttribute('name')].filter(Boolean).join(' ')).slice(0, 60);
const vorderstes = baum => baum.filter(e => e.matches('dialog[open],[role=dialog],[role=alertdialog],[aria-modal=true]') && da(e)).pop() || null;
const liegtIn = (e, k) => { for (let x = e; x; x = x.parentNode || x.host) if (x === k) return true; return false; };
"""

# Seite lesen: {n, fenster, vorn, hier, fern, text, stand}. Jedes Element bekommt seine Nummer als data-fp.
SEITE = "(arg) => {" + _HILFE + r"""
  const sel = 'a[href],button,input:not([type=hidden]),select,textarea,summary,[role=button],[role=link],[role=tab],[role=menuitem],[role=menuitemcheckbox],[role=menuitemradio],[role=checkbox],[role=radio],[role=option],[role=switch],[role=combobox],[role=textbox],[contenteditable=""],[contenteditable=true],[onclick]';
  const baum = alle(document), fenster = vorderstes(baum), funde = [], links = new Map(), oft = new Map();
  for (const e of baum) if (e.hasAttribute('data-fp')) e.removeAttribute('data-fp');
  let n = arg.start;
  for (const e of baum) {
    if (!e.matches(sel)) continue;
    const a = art(e), tag = e.tagName.toLowerCase(), rolle = e.getAttribute('role') || '';
    const versteckt = tag === 'input' && (a === 'file' || (/^(checkbox|radio)$/.test(a) && [...(e.labels || [])].some(da)));  // oft unsichtbar, bedient wird das Schild daneben
    if (!da(e) && !versteckt) continue;
    const bez = name(e), roh = e.getAttribute('href') || '';
    if (tag === 'a' && !e.hasAttribute('onclick') && !/^(#|javascript:|$)/i.test(roh)) {  // Bild und Überschrift mit demselben Ziel: einmal reicht
      const alt = links.get(e.href);
      if (alt !== undefined && (!bez || alt === bez)) continue;
      if (alt === undefined) links.set(e.href, bez);
    }
    n++; e.setAttribute('data-fp', n);
    const sorte = tag === 'a' || rolle === 'link' ? 'Link' : tag === 'button' || rolle === 'button' || (tag === 'input' && !feld(e)) ? 'Knopf' : tag === 'select' ? 'Auswahl'
      : tag === 'textarea' || frei(e) || rolle === 'textbox' ? 'Textfeld' : a === 'checkbox' || rolle === 'checkbox' || rolle === 'switch' ? 'Kästchen' : a === 'radio' || rolle === 'radio' ? 'Option'
      : a === 'file' ? 'Datei-Auswahl' : tag === 'input' ? 'Eingabe' + (a && a !== 'text' ? '(' + a + ')' : '') : tag === 'summary' ? 'Aufklappen' : rolle || 'klickbar';
    let mehr = '';
    const w = wert(e);
    if (w && w !== '✓') mehr += ' = "' + zu(w).slice(0, 60) + '"';
    if (tag === 'select') { const o = [...e.options].map(x => zu(x.text)); mehr += ' Optionen: ' + o.slice(0, 12).join(' | ') + (o.length > 12 ? ' | … (' + o.length + ')' : ''); }
    if (w === '✓' || e.getAttribute('aria-checked') === 'true' || e.getAttribute('aria-pressed') === 'true') mehr += ' [an]';
    if (e.getAttribute('aria-selected') === 'true') mehr += ' [gewählt]';
    if (e.getAttribute('aria-expanded') === 'true') mehr += ' [offen]';
    if (e.disabled || e.getAttribute('aria-disabled') === 'true') mehr += ' [gesperrt]';
    if (e.required && !w) mehr += ' [Pflicht]';
    if (arg.ziele && tag === 'a' && !/^(#|javascript:)/i.test(roh)) mehr += ' → ' + e.href.slice(0, 160);
    const r = e.getBoundingClientRect(), k = sorte + bez;
    oft.set(k, (oft.get(k) || 0) + 1);
    funde.push({e, n, sorte, bez, mehr, k, wo: fenster && liegtIn(e, fenster) ? 'vorn' : r.bottom < 0 || r.top > innerHeight || r.right < 0 || r.left > innerWidth ? 'fern' : 'hier'});
    if (n - arg.start >= 400) break;
  }
  const umfeld = f => {  // „Löschen“ steht zehnmal da? Dann sagen, wozu es gehört
    for (let k = f.e.parentElement, i = 0; k && i < 6; k = k.parentElement, i++) {
      const t = zu(k.innerText).replace(f.bez, '').trim();
      if (t.length > 2) return t.length < 400 ? ' (bei: ' + t.slice(0, 50) + ')' : '';
    }
    return '';
  };
  const aus = {n, fenster: null, vorn: [], hier: [], fern: []};
  for (const f of funde) aus[f.wo].push('[' + f.n + '] ' + f.sorte + (f.bez ? ' "' + f.bez + '"' : wink(f.e) ? ' (ohne Text, ' + wink(f.e) + ')' : '') + (f.sorte !== 'Link' && oft.get(f.k) > 1 ? umfeld(f) : '') + f.mehr);
  if (fenster) { const h = fenster.querySelector('h1,h2,h3,[role=heading]'); aus.fenster = zu(fenster.getAttribute('aria-label') || (h && h.innerText)).slice(0, 80); }
  const b = document.body, m = document.querySelector('main,article,[role=main]');
  let text = '';
  if (b && scrollY < 200) { const t = m ? m.innerText : ''; text = zu(t).length > 200 ? t : b.innerText; }
  else if (b) {  // nach dem Scrollen: was jetzt zu sehen ist
    const lauf = document.createTreeWalker(b, NodeFilter.SHOW_TEXT); let zeile = null;
    while (lauf.nextNode() && text.length < 4000) {
      const k = lauf.currentNode.parentElement; if (!k || /^(SCRIPT|STYLE|NOSCRIPT)$/.test(k.tagName) || !zu(lauf.currentNode.data)) continue;
      const r = k.getBoundingClientRect(); if (r.bottom < 0 || r.top > innerHeight || !da(k)) continue;
      text += (zeile !== null && Math.abs(r.top - zeile) > 4 ? '\n' : ' ') + zu(lauf.currentNode.data); zeile = r.top;
    }
  }
  if (fenster) text = zu(fenster.innerText).slice(0, 800) + '\n\n' + text;
  aus.text = text.replace(/\n{3,}/g, '\n\n').trim().slice(0, arg.zeichen);
  const hoehe = Math.max(document.documentElement.scrollHeight, 1);
  aus.stand = hoehe > innerHeight * 1.3 ? [Math.round(scrollY / hoehe * 100), Math.min(100, Math.round((scrollY + innerHeight) / hoehe * 100))] : null;
  return aus;
}"""

# Was passiert bei diesem Element? {name, alles, link, felder, zahlung}
VERRAT = "(e) => {" + _HILFE + r"""
  const felder = [], kasten = e.form || e.closest('form') || document;
  let zahlung = false;
  for (const x of alle(kasten)) {
    if (!(feld(x) || frei(x)) || art(x) === 'hidden') continue;
    const w = wert(x); if (!zu(w)) continue;
    if (/cc-/.test(x.getAttribute('autocomplete') || '')) zahlung = true;
    if (felder.length < 25) felder.push([name(x) || 'Text', w.trim().slice(0, 2000)]);
  }
  const roh = e.getAttribute('href') || '';
  return {name: name(e), alles: [name(e), zu(e.innerText).slice(0, 200), feld(e) ? '' : e.value, e.getAttribute('title'), wink(e)].filter(Boolean).join(' · '),
          link: e.tagName === 'A' && !e.hasAttribute('onclick') && !/^(#|javascript:|$)/i.test(roh), felder, zahlung};
}"""

# Was löst Enter (oder die Leertaste) in diesem Element aus? → „suche“, „nachricht“, „knopf“ (dann steht er in .knopf als Element) oder ""
ENTER = "(e) => {" + _HILFE + r"""
  if (!e || !e.closest) return {art: '', knopf: null};
  if (!feld(e) && !frei(e) && e.matches('button,a[href],input,summary,[role=button],[role=link],[role=menuitem],[onclick]')) return {art: 'knopf', knopf: e};
  const f = e.form || e.closest('form');
  if (art(e) === 'search' || /^(searchbox|combobox)$/.test(e.getAttribute('role') || '') || (f && (f.getAttribute('role') === 'search' || /search|suche/i.test(f.getAttribute('action') || '')))
      || /^(q|query|s|k|search|suche|suchbegriff|keyword)$/i.test(e.name || '')) return {art: 'suche', knopf: null};
  if (e.tagName === 'TEXTAREA' || frei(e)) return {art: 'nachricht', knopf: e};
  const k = f && [...f.querySelectorAll('button,input')].find(x => /^(submit|image)$/.test(x.type));
  return {art: k ? 'knopf' : '', knopf: k || null};
}"""

# Welches Element hat gerade den Fokus (auch in Schatten-Bereichen)?
FOKUS = "() => { let a = document.activeElement; while (a && a.shadowRoot && a.shadowRoot.activeElement) a = a.shadowRoot.activeElement; return a; }"

# Warten, bis sich auf der Seite nichts mehr bewegt (höchstens 1,5 s)
RUHE = """() => new Promise(r => {
  let t, ende; const o = new MutationObserver(() => { clearTimeout(t); t = setTimeout(fertig, 200); });
  function fertig() { clearTimeout(t); clearTimeout(ende); o.disconnect(); r(true); }
  o.observe(document, {childList: true, subtree: true, characterData: true});
  t = setTimeout(fertig, 200); ende = setTimeout(fertig, 1500);
})"""

# Cookie-Hinweis ablehnen, wenn es dafür einen Knopf gibt → dessen Beschriftung. „kommt“: Es ist einer da, aber (noch) ohne Knopf.
COOKIES = "() => {" + _HILFE + r"""
  const nein = new RegExp('^(' + [
    '(alle[s]? )?(optionalen )?(cookies )?ablehnen( und (schließen|weiter|fortfahren))?', 'nur (technisch )?(notwendige|erforderliche|essenzielle|essentielle|funktionale)n?( cookies)?( (akzeptieren|erlauben|zulassen|verwenden|speichern))?',
    'nicht (zustimmen|einverstanden|akzeptieren)', 'ohne (einwilligung|zustimmung|cookies)( fortfahren| weiter)?', 'weiter ohne (einwilligung|zustimmung|cookies)', 'nein,? danke',
    '(reject|decline|refuse|deny)( all| optional)?( cookies)?', '(use |accept |allow )?(only )?(strictly )?(necessary|essential)( cookies)?( only)?', 'continue without (accepting|consent|agreeing)'].join('|') + ')$', 'i');
  const thema = /cookie|consent|einwillig|datenschutz|privatsph|tracking|privacy|gdpr|dsgvo/i;
  const baum = alle(document);
  const drin = e => { for (let k = e.parentNode, i = 0; k && i < 14; k = k.parentNode || k.host, i++) {
      if (k === document.body || k === document) return window !== top && thema.test(zu(document.body.innerText).slice(0, 3000));
      if (k.nodeType === 1 && (thema.test(wink(k) + ' ' + (k.getAttribute('aria-label') || '')) || thema.test(zu(k.innerText).slice(0, 3000)))) return true;
    } return false; };
  for (const e of baum) {
    if (!e.matches('button,a,[role=button],input[type=button],input[type=submit]') || !da(e)) continue;
    const t = zu(e.innerText || e.value || e.getAttribute('aria-label')).replace(/[\s›»→×.!]+$/, '');
    if (t.length < 60 && nein.test(t) && drin(e)) { e.click(); return t; }
  }
  return baum.some(e => /cookie|consent|usercentrics|sp_message|onetrust|didomi/i.test(e.id || '')) ? 'kommt' : '';
}"""

# Rollen: die Seite, sonst der größte Kasten mit eigener Rollleiste (bei offenem Fenster der darin) → hat sich etwas bewegt?
ROLLEN = "(dy) => {" + _HILFE + r"""
  const baum = alle(document), fenster = vorderstes(baum), s = document.scrollingElement || document.documentElement;
  if (!fenster) { const alt = s.scrollTop; s.scrollBy({top: dy, behavior: 'instant'}); if (Math.abs(s.scrollTop - alt) > 1) return true; }
  let bester = null, groesse = 0;
  for (const e of baum) {
    if (e.scrollHeight < e.clientHeight + 40 || e.clientHeight < 100 || (fenster && !liegtIn(e, fenster)) || !/auto|scroll/.test(getComputedStyle(e).overflowY)) continue;
    if (e.clientWidth * e.clientHeight > groesse) { groesse = e.clientWidth * e.clientHeight; bester = e; }
  }
  if (!bester) return false;
  const alt = bester.scrollTop; bester.scrollBy({top: dy, behavior: 'instant'}); return Math.abs(bester.scrollTop - alt) > 1;
}"""

TEXT = "() => { const m = document.querySelector('main,article,[role=main]'), b = document.body, t = m ? m.innerText : ''; return (t.trim().length > 200 ? t : b ? b.innerText : '').replace(/\\n{3,}/g, '\\n\\n').trim(); }"
FELDART = "(e) => ({tag: e.tagName, art: (e.type || '').toLowerCase(), zu: !!(e.disabled || e.readOnly), optionen: e.tagName === 'SELECT' ? [...e.options].map(o => o.text.trim()).slice(0, 60) : []})"
