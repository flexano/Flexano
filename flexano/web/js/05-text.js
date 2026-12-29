// Flexano Dashboard – Teil: Text mit Formatierung (Markdown) → HTML, für Chat, Notizen, Berichte.
// Alle Teile werden in Reihenfolge (app.js, dann js/*.js nach Namen) zu EINEM Skript zusammengesetzt –
// gemeinsame Namen (S, $, t, api …) kommen aus app.js.

/** Zeile für Zeile, damit auch eine halbe Antwort (Flexano schreibt noch) richtig aussieht. Alles Fremde geht durch esc(). */
function md(src) { return mdTeile(String(src || "").replace(/\r\n?/g, "\n").replace(/[\u0000\u0001]/g, "").replace(/\t/g, "    ").split("\n")); }

const MD_PUNKT = /^(\s*)([-*+•]|\d{1,4}[.)])\s+(.*)$/, MD_ZAUN = /^\s*(`{3,}|~{3,})\s*([^`]*)$/, MD_KOPF = /^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$/, MD_STRICH = /^\s{0,3}([-*_])(\s*\1){2,}\s*$/;
const MD_TRENNER = /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$/;
const mdTabelle = (z, i) => /\|/.test(z[i]) && (/^\s*\|.*\|\s*$/.test(z[i]) || (i + 1 < z.length && /\|/.test(z[i + 1]) && MD_TRENNER.test(z[i + 1])));
const mdEinzug = (s) => s.length - s.trimStart().length;

function mdTeile(z) {
  let out = "", i = 0, m;
  while (i < z.length) {
    if (!z[i].trim()) i++;
    else if ((m = z[i].match(MD_ZAUN))) {  // Code. Fehlt das Ende noch, gilt alles Weitere als Code
      const ein = mdEinzug(z[i]), zu = new RegExp("^\\s*" + m[1][0] + "{" + m[1].length + ",}\\s*$"), code = [];
      for (i++; i < z.length && !zu.test(z[i]); i++) code.push(z[i].slice(Math.min(ein, mdEinzug(z[i]))));
      i++; out += mdCode(code.join("\n"), m[2].trim().split(/\s/)[0]);
    }
    else if ((m = z[i].match(MD_KOPF))) { out += m[1].length < 3 ? `<h3>${mdZeile(m[2])}</h3>` : `<h4>${mdZeile(m[2])}</h4>`; i++; }
    else if (MD_STRICH.test(z[i])) { out += "<hr>"; i++; }
    else if (mdTabelle(z, i)) { const j = i; while (i < z.length && z[i].trim() && /\|/.test(z[i])) i++; out += mdTab(z.slice(j, i)); }
    else if (/^\s{0,3}>/.test(z[i])) { const q = []; for (; i < z.length && /^\s{0,3}>/.test(z[i]); i++) q.push(z[i].replace(/^\s{0,3}>\s?/, "")); out += `<blockquote>${mdTeile(q)}</blockquote>`; }
    else if (MD_PUNKT.test(z[i])) { const [html, n] = mdListe(z, i); out += html; i = n; }
    else {
      const p = [];
      do p.push(mdZeile(z[i++].trim()));
      while (i < z.length && z[i].trim() && !MD_ZAUN.test(z[i]) && !MD_KOPF.test(z[i]) && !MD_STRICH.test(z[i]) && !/^\s{0,3}>/.test(z[i]) && !MD_PUNKT.test(z[i]) && !mdTabelle(z, i));
      out += `<p>${p.join("<br>")}</p>`;
    }
  }
  return out;
}

/** Liste ab Zeile i, auch verschachtelt. Was eingerückt darunter steht, gehört zum Punkt. → [HTML, nächste Zeile] */
function mdListe(z, i) {
  const erst = z[i].match(MD_PUNKT), ein = erst[1].length, zahl = /\d/.test(erst[2]), punkte = [];
  while (i < z.length) {
    const m = z[i].match(MD_PUNKT);
    if (m && m[1].length <= ein + 1 && m[1].length >= ein && /\d/.test(m[2]) === zahl && !MD_STRICH.test(z[i])) { punkte.push([m[3]]); i++; continue; }
    let j = i; while (j < z.length && !z[j].trim()) j++;  // Leerzeilen dazwischen: Geht die Liste danach weiter?
    if (j >= z.length || !punkte.length) break;
    const w = z[j].match(MD_PUNKT);
    if (mdEinzug(z[j]) > ein + 1) { const p = punkte.at(-1), tief = mdEinzug(z[j]); if (j > i) p.push(""); for (i = j; i < z.length && z[i].trim() && mdEinzug(z[i]) > ein + 1; i++) p.push(z[i].slice(Math.min(tief, mdEinzug(z[i])))); }
    else if (j > i && w && w[1].length >= ein && w[1].length <= ein + 1 && /\d/.test(w[2]) === zahl) i = j;
    else break;
  }
  const li = punkte.map((p) => {
    const k = p[0].match(/^\[([ xX])\]\s+(.*)$/), rest = p.length > 1 ? mdTeile(p.slice(1)) : "";
    return k ? `<li class="mdk">${`<input type="checkbox" disabled${k[1] === " " ? "" : " checked"}> `}${mdZeile(k[2])}${rest}</li>` : `<li>${mdZeile(p[0])}${rest}</li>`;
  }).join("");
  const ab = zahl ? parseInt(erst[2], 10) : 1;
  return [zahl ? `<ol${ab === 1 ? "" : ` start="${ab}"`}>${li}</ol>` : `<ul>${li}</ul>`, i];
}

function mdTab(z) {
  const teile = (s) => s.trim().replace(/^\|/, "").replace(/\|$/, "").replace(/\\\||`[^`]*`/g, (x) => (x[0] === "`" ? x.replace(/\|/g, "\u0001") : "\u0001")).split("|").map((c) => c.trim().replace(/\u0001/g, "|"));
  const kopf = z.length > 1 && MD_TRENNER.test(z[1]), seite = kopf ? teile(z[1]).map((c) => (/^:-+:$/.test(c) ? "center" : /-:$/.test(c) ? "right" : "")) : [];
  const reihe = (s, tag) => `<tr>${teile(s).map((c, n) => `<${tag}${seite[n] ? ` style="text-align:${seite[n]}"` : ""}>${mdZeile(c)}</${tag}>`).join("")}</tr>`;
  return `<div class="mdt"><table>${kopf ? `<thead>${reihe(z[0], "th")}</thead>` : ""}<tbody>${z.filter((s, n) => !(kopf && n < 2) && !(/^[\s|:-]+$/.test(s) && /-/.test(s))).map((s) => reihe(s, "td")).join("")}</tbody></table></div>`;
}

function mdCode(code, art) {
  return `<div class="codeb"><div class="codeh"><span>${esc(art || t("Code"))}</span><button type="button" onclick="codeKopieren(this)">${ic("copy", "ic sm")} ${t("Kopieren")}</button></div><pre><code>${esc(code)}</code></pre></div>`;
}
function codeKopieren(b) { copyText(b.closest(".codeb").querySelector("code").textContent); }

/** Eine Zeile: Code, Bilder, Links, fett, kursiv, durchgestrichen. Fertige Teile liegen so lange als Platzhalter bereit. */
function mdZeile(s) {
  const halt = [], h = (x) => `\u0001${halt.push(x) - 1}\u0001`;
  s = s.replace(/(`+)([^`]|[^`][\s\S]*?[^`])\1(?!`)/g, (_, b, c) => h(`<code>${esc(c)}</code>`)).replace(/\\([\\`*_{}[\]()#+\-.!|~>])/g, (_, c) => h(esc(c)));
  s = esc(s);
  const ADR = "(?:&lt;)?((?:[^\\s()&]|&amp;|\\([^\\s()]*\\))+)(?:&gt;)?(?:\\s+&quot;[^)]*?&quot;)?";
  s = s.replace(new RegExp("!\\[([^\\]]*)\\]\\(\\s*" + ADR + "\\s*\\)", "g"), (_, a, u) => h(mdBild(u, a)))
    .replace(new RegExp("\\[([^\\]]+)\\]\\(\\s*" + ADR + "\\s*\\)", "g"), (ganz, a, u) => /^(https?:|mailto:|tel:)/i.test(u) ? h(`<a href="${u}" target="_blank" rel="noopener">`) + a + h("</a>")
      : /^(file:\/\/)?[/~]/.test(u) && !u.startsWith("//") ? h(`<a href="#show" onclick="event.preventDefault();show('show');showOpen(${js(mdRoh(u).replace(/^file:\/\//, ""))})">`) + a + h("</a>") : ganz)
    .replace(/(^|[\s(>;„“"'*_])(https?:\/\/[^\s<\u0001]+)/g, (_, v, u) => {
      const ende = u.search(/&(quot|gt|lt|#39);/); let link = ende >= 0 ? u.slice(0, ende) : u;
      link = link.replace(/[.,;:!?*_“”…]+$/, ""); if (link.endsWith(")") && !link.includes("(")) link = link.slice(0, -1).replace(/[.,;:!?]+$/, "");
      return v + h(`<a href="${link}" target="_blank" rel="noopener">${link}</a>`) + u.slice(link.length);
    })
    .replace(/\*\*\*(\S(?:[^*]*?\S)?)\*\*\*/g, "<b><i>$1</i></b>")
    .replace(/\*\*(\S(?:[\s\S]*?\S)?)\*\*/g, "<b>$1</b>").replace(/(^|[^\w])__(\S(?:.*?\S)?)__(?!\w)/g, "$1<b>$2</b>")
    .replace(/(^|[^\w*])\*([^\s*](?:[^*]*?[^\s*])?)\*(?![\w*])/g, "$1<i>$2</i>").replace(/(^|[\s([;>„])_([^\s_](?:[^_]*?[^\s_])?)_(?!\w)/g, "$1<i>$2</i>")
    .replace(/~~(\S(?:.*?\S)?)~~/g, "<s>$1</s>").replace(/&lt;br\s*\/?&gt;/gi, "<br>");
  for (let n = 0; n < 4 && s.includes("\u0001"); n++) s = s.replace(/\u0001(\d+)\u0001/g, (_, k) => halt[+k]);
  return s;
}
const mdRoh = (s) => s.replace(/&(amp|lt|gt|quot|#39);/g, (_, k) => ({ amp: "&", lt: "<", gt: ">", quot: '"', "#39": "'" }[k]));

/** Eigene Bilder sofort zeigen. Bilder aus dem Internet erst nach einem Klick: Schon das Laden verrät dem anderen Server etwas. */
function mdBild(u, a) {
  if (/^(\/api\/|\/web\/|data:image\/)/i.test(u)) return `<img src="${u}" alt="${a}">`;
  if (/^(file:\/\/)?[/~]/.test(u) && !u.startsWith("//")) return `<img src="/api/file?path=${encodeURIComponent(mdRoh(u).replace(/^file:\/\//, ""))}" alt="${a}">`;
  if (!/^https?:\/\//i.test(u)) return a;
  let ort = ""; try { ort = new URL(mdRoh(u)).hostname.replace(/^www\./, ""); } catch (e) { return a; }
  return `<button type="button" class="btn sm mdb" data-u="${u}" data-a="${a}" onclick="mdBildLaden(this)">${ic("image", "ic sm")} ${t("Bild von {ort} laden", { ort: esc(ort) })}${a ? `: ${a}` : ""}</button>`;
}
function mdBildLaden(b) {
  const i = new Image(); i.referrerPolicy = "no-referrer"; i.alt = b.dataset.a; i.onerror = () => { i.replaceWith(b); toast(t("Das Bild lässt sich nicht laden.")); }; i.src = b.dataset.u; b.replaceWith(i);
}
