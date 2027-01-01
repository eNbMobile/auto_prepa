"""Mail « téléphone hors ligne » du worker gmailpush (Debounce, sans demande en attente)."""
import os
import shutil
import subprocess

import pytest

import alerte_telephone

ICI = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

SCENARIO = """
import assert from 'node:assert';
import { readFileSync } from 'node:fs';
const source = readFileSync(process.argv[1], 'utf8');
const { Debounce } = await import('data:text/javascript;base64,' + Buffer.from(source).toString('base64'));
const MIN = 60000;
let now = Date.UTC(2027, 0, 1, 17), github = 204, mails = [];
Date.now = () => now;
console.log = () => {};
globalThis.fetch = async (url, { body }) => {
  mails.push([url.split('/').at(-2), JSON.parse(body).inputs]);
  return new Response(null, { status: github });
};
const m = new Map();
let alarme = null;
const storage = {
  get: async (c) => m.get(c),
  put: async (c, v) => { for (const [k, x] of typeof c === 'string' ? [[c, v]] : Object.entries(c)) m.set(k, x); },
  delete: async (c) => m.delete(c),
  list: async ({ prefix }) => new Map([...m].filter(([c]) => c.startsWith(prefix))),
  getAlarm: async () => alarme, setAlarm: async (t) => { alarme = t; }, deleteAlarm: async () => { alarme = null; },
};
const d = new Debounce({ storage }, { GH_TOKEN: 'x' });
const appel = (chemin, corps) => d.fetch(new Request('https://debounce' + chemin,
  { method: 'POST', body: JSON.stringify(corps ?? {}) }));
async function avancer(minutes, { bat = false } = {}) {
  for (let i = 0; i < minutes; i++) {
    now += MIN;
    if (bat) await appel('/battement');
    for (let n = 0; alarme !== null && alarme <= now; n++) {
      assert(n < 5, 'alarme en boucle');
      alarme = null;
      await d.alarm();
    }
  }
}
await avancer(60, { bat: true });
assert.equal(mails.length, 0);                    // vivant : rien
await avancer(14);
assert.equal(mails.length, 0);                    // redémarrage : rien
await avancer(300);
assert.equal(mails.length, 1);                    // une fois par coupure
assert.equal(mails[0][0], 'alerte_telephone.yml');
assert.equal(mails[0][1].taches, '');
assert.match(mails[0][1].suite, /01\\/01\\/2027 à 19:00/);
await avancer(5, { bat: true });
await avancer(20);
assert.equal(mails.length, 2);                    // nouvelle coupure
await avancer(5, { bat: true });
github = 500;
await avancer(16);
assert.equal(mails.length, 3);
github = 204;
await avancer(60);
assert.equal(mails.length, 4);                    // échec : un nouvel essai, pas de boucle
await avancer(5, { bat: true });
await appel('/relais', { suspendu: true });
await avancer(60);
assert.equal(mails.length, 4);                    // secours suspendu : aucun mail
await appel('/relais', { suspendu: false });
await avancer(1);
assert.equal(mails.length, 5);
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node absent")
def test_silence(tmp_path):
    scenario = tmp_path / "scenario.mjs"
    scenario.write_text(SCENARIO.replace("process.argv[1]", "process.argv[2]"), encoding="utf-8")
    p = subprocess.run(["node", str(scenario),
                        os.path.join(ICI, "cloudflare/gmail-push-worker/src/index.js")],
                       capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, p.stderr


def test_mail_hors_ligne(monkeypatch):
    envois = []
    monkeypatch.setattr(alerte_telephone, "_envoyer", lambda s, t: envois.append((s, t)) or True)
    monkeypatch.setenv("TACHES", "")
    monkeypatch.setenv("SUITE", "Dernier signe de vie : 18:00.")
    assert alerte_telephone.main()
    assert envois[0][0] == "Téléphone hors ligne" and "18:00" in envois[0][1]
