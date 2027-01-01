"""Historique de la batterie : téléphone → gmailpush → carte de la page wf (pas wf2)."""
import os
import re
import shutil
import subprocess

import pytest

import relais_telephone as rt

ICI = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_releves_gardes_sans_reseau(monkeypatch):
    recus, panne = [], [True]

    def post(url, corps, **_):
        if panne[0]:
            raise OSError
        recus.append(corps)
    monkeypatch.setattr(rt, "_post", post)
    rt._RELEVES_BATTERIE.clear()
    rt._RELEVES_BATTERIE.append([1, 50, False, 13.0])
    with pytest.raises(OSError):
        rt.envoyer_battement()
    rt._RELEVES_BATTERIE.append([2, 49, False, 13.0])
    panne[0] = False
    rt.envoyer_battement()
    rt.envoyer_battement()
    assert recus == [{"batterie": [[1, 50, False, 13.0], [2, 49, False, 13.0]]}, {}]


SCENARIO = """
import assert from 'node:assert';
import { readFileSync } from 'node:fs';
const charger = async (f) => import('data:text/javascript;base64,' + readFileSync(f).toString('base64'));
const { Debounce } = await charger(process.argv[2]);
const wf = (await charger(process.argv[3])).default;
console.log = () => {};
const m = new Map();
const storage = {
  get: async (c) => m.get(c),
  put: async (c, v) => { for (const [k, x] of typeof c === 'string' ? [[c, v]] : Object.entries(c)) m.set(k, x); },
  delete: async (c) => m.delete(c), list: async () => new Map(),
  getAlarm: async () => 1, setAlarm: async () => {}, deleteAlarm: async () => {},
};
const d = new Debounce({ storage }, {});
const battre = async (body) => assert.equal((await d.fetch(
  new Request('https://debounce/battement', { method: 'POST', body }))).status, 200);
const now = Date.now(), J = 86400000;
const a = [now - 2000, 60, false, 13.2], b = [now - 1000, 61, true, 14];
await battre(JSON.stringify({ batterie: [b] }));
await battre(JSON.stringify({ batterie: [a, b, [now - 8 * J, 5, false, 1], [now, 101, false, 1], [now, 'x'], null] }));
await battre('{}');
await battre('');
await battre('{"batterie": 3}');
const env = (MASQUER) => ({ MASQUER, DEBOUNCE: { idFromName: () => 1,
  get: () => ({ fetch: (u, o) => d.fetch(new Request(u, o)) }) } });
const lire = (chemin, masquer) => wf.fetch(new Request('https://wf' + chemin), env(masquer), {});
assert.deepEqual(await (await lire('/batterie')).json(), { ok: true, releves: [a, b] });
assert((await (await lire('/')).text()).includes('data-carte="batterie"'));
const masquer = process.argv[4];
assert.equal((await lire('/batterie', masquer)).status, 404);
assert(!(await (await lire('/', masquer)).text()).includes('data-carte="batterie"'));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node absent")
def test_workers(tmp_path):
    cf = os.path.join(ICI, "cloudflare")
    with open(os.path.join(cf, "dashboard2-worker/wrangler.toml"), encoding="utf-8") as f:
        masquer = re.search(r'^MASQUER = "(.*)"', f.read(), re.M).group(1)
    scenario = tmp_path / "scenario.mjs"
    scenario.write_text(SCENARIO, encoding="utf-8")
    p = subprocess.run(["node", str(scenario), os.path.join(cf, "gmail-push-worker/src/index.js"),
                        os.path.join(cf, "dashboard-worker/src/index.js"), masquer],
                       capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, p.stderr
