// Gemeinsame Helfer der App-Seiten
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const EN = !/^de/i.test(navigator.language || "de");
// Übersetzung: deutscher Text ist der Schlüssel; Englisch steht in EN_TEXT der jeweiligen Seite bzw. hier
const EN_COMMON = {
  "Das ist kein Flexano-Kopplungs-Code.": "This is not a Flexano pairing code.",
  "Im QR-Code fehlt der Kopplungs-Code.": "The pairing code is missing in the QR code.",
  "Am PC ist weder „Im Heimnetz“ noch der Tunnel eingeschaltet.": "Neither “On the home network” nor the tunnel is turned on on the PC.",
  "PC nicht erreichbar. Ist das Handy im selben WLAN – oder der Tunnel am PC an?": "PC not reachable. Is the phone on the same Wi-Fi – or is the tunnel on the PC turned on?",
  "PC nicht erreichbar": "PC not reachable", "PC nicht erreichbar – ist er an?": "PC not reachable – is it on?",
  "Im WLAN nicht erreichbar": "Not reachable on Wi-Fi", "Privates Netz nicht erreichbar": "Private network not reachable", "Tunnel nicht erreichbar": "Tunnel not reachable",
  "Ohne Kamera-Erlaubnis kann ich den QR-Code nicht lesen. Du kannst den Link auch einfügen.": "Without camera permission I can't read the QR code. You can also paste the link.",
  "Bitte zuerst die App öffnen und mit deinem PC koppeln.": "Please open the app first and connect it to your PC.",
  "PC gerade nicht erreichbar – die fertigen Widgets gehen trotzdem.": "PC not reachable right now – the built-in widgets still work.",
  "Prüfsumme stimmt nicht – Update verworfen": "Checksum does not match – update discarded", "Fehler": "Error",
};
function t(s) { return EN ? ((window.EN_TEXT || {})[s] || EN_COMMON[s] || s) : s; }
// Meldungen aus der App: „Text“, „Text (Einzelheiten)“ oder „Fehler 500“
function appText(s) {
  s = String(s || "");
  const m = /^(.+?)( \(.*\)| \d+)$/s.exec(s);
  return EN && !EN_COMMON[s] && m && EN_COMMON[m[1]] ? EN_COMMON[m[1]] + m[2] : t(s);
}
function translatePage() {
  if (!EN) return;
  document.documentElement.lang = "en";
  document.querySelectorAll("[data-t]").forEach((el) => { el.innerHTML = t(el.innerHTML.trim()); });
  document.querySelectorAll("[data-tp]").forEach((el) => { el.placeholder = t(el.placeholder); });
}
const LOGO = `<svg viewBox="100 76 370 365" width="62%" height="62%"><path d="M120 172 V416 H202 V292 H304 L330 222 H202 V172 Z" fill="#fff"/><path d="M120 96 H372 L344 172 H120 Z" fill="#fff"/><circle cx="386" cy="356" r="64" fill="#2bc8e0"/></svg>`;
document.addEventListener("DOMContentLoaded", () => { document.querySelectorAll(".logo").forEach((l) => (l.innerHTML = LOGO)); translatePage(); });
const app = window.App || null;
function msg(id, kind, text) { const m = $(id); if (!m) return; m.className = "msg " + kind; m.textContent = appText(text); m.classList.toggle("hide", !text); }
