"""long_history.json in Cloudflare KV (scripts/state.py): pull, merged saves, never losing a video."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import state  # noqa: E402

KEY = "quran-long-videos%2Flong_history.json"


class Resp:
    def __init__(self, status=200, content=b"", js=None):
        self.status_code, self.content, self._js = status, content, js

    @property
    def ok(self):
        return 200 <= self.status_code < 300

    def json(self):
        return self._js


class FakeKV:
    def __init__(self):
        self.values, self.meta, self.puts = {}, {}, 0
        self.on_get = None   # hook: simulate another run saving in between

    def __call__(self, method, url, headers=None, timeout=None, files=None, **kw):
        assert headers["Authorization"] == "Bearer TOKEN"
        key = url.split("/")[-1]
        if method == "PUT":
            self.puts += 1
            self.values[key] = files["value"][1]
            self.meta[key] = json.loads(files["metadata"][1])
            return Resp(200, js={"success": True})
        if self.on_get:
            self.on_get(self)
        if key not in self.values:
            return Resp(404)
        return Resp(200, self.values[key])


def doc(*ids):
    return {"videos": [{"video_id": i, "date": f"2026-11-{10 + n:02d}T05:05:00+00:00", "channel": "ar"}
                       for n, i in enumerate(ids)]}


class StateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.kv = FakeKV()
        for target, value in [(state.requests, "request"), ]:
            p = mock.patch.object(target, value, self.kv)
            p.start()
            self.addCleanup(p.stop)
        for name, value in [("ROOT", self.tmp), ("BASELINE", self.tmp / ".state_pulled.json")]:
            p = mock.patch.object(state, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(state.time, "sleep", lambda s: None)
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.dict("os.environ", {"CF_ACCOUNT_ID": "a", "CF_KV_NAMESPACE_ID": "n", "CF_API_TOKEN": "TOKEN"})
        p.start()
        self.addCleanup(p.stop)
        self.hist = self.tmp / "long_history.json"

    def kv_ids(self):
        return [v["video_id"] for v in json.loads(self.kv.values[KEY])["videos"]]

    def test_first_run_copies_the_repo_file_to_kv(self):
        self.hist.write_text(json.dumps(doc("a", "b")))
        self.assertEqual(state.main(["pull"]), 0)
        self.assertEqual(self.kv_ids(), ["a", "b"])
        self.assertEqual(self.kv.meta[KEY]["saved_at"], "")   # a copy is not a new video

    def test_new_video_is_added(self):
        self.kv.values[KEY] = json.dumps(doc("a")).encode()
        self.assertEqual(state.main(["pull"]), 0)
        self.hist.write_text(json.dumps(doc("a", "b")))
        self.assertEqual(state.main(["push", "long_history.json"]), 0)
        self.assertEqual(self.kv_ids(), ["a", "b"])
        self.assertTrue(self.kv.meta[KEY]["saved_at"].endswith("Z"))

    def test_two_videos_finishing_together_both_stay(self):
        """run 1 pulled [a]; meanwhile run 2 saved [a, c]; run 1 saves [a, b] -> KV keeps a, b and c."""
        self.kv.values[KEY] = json.dumps(doc("a")).encode()
        self.assertEqual(state.main(["pull"]), 0)
        self.kv.values[KEY] = json.dumps(doc("a", "c")).encode()          # the other run's save
        self.hist.write_text(json.dumps(doc("a", "b")))
        self.assertEqual(state.main(["push", "long_history.json"]), 0)
        self.assertEqual(sorted(self.kv_ids()), ["a", "b", "c"])

    def test_concurrent_overwrite_is_repaired(self):
        """the other run overwrites KV right after our save (without b): we notice and save again."""
        self.kv.values[KEY] = json.dumps(doc("a")).encode()
        self.assertEqual(state.main(["pull"]), 0)
        hits = {"n": 0}

        def other_run(kv):
            hits["n"] += 1
            if kv.puts == 1 and hits["n"] == 2:                         # first read-back after our 1st save
                kv.values[KEY] = json.dumps(doc("a", "c")).encode()

        self.kv.on_get = other_run
        self.hist.write_text(json.dumps(doc("a", "b")))
        self.assertEqual(state.main(["push", "long_history.json"]), 0)
        self.assertEqual(sorted(self.kv_ids()), ["a", "b", "c"])
        self.assertEqual(self.kv.puts, 2)

    def test_unchanged_history_is_not_saved(self):
        self.kv.values[KEY] = json.dumps(doc("a")).encode()
        self.assertEqual(state.main(["pull"]), 0)
        self.assertEqual(state.main(["push", "long_history.json"]), 0)
        self.assertEqual(self.kv.puts, 0)

    def test_not_configured_fails(self):
        with mock.patch.dict("os.environ", {"CF_API_TOKEN": ""}):
            self.assertEqual(state.main(["pull"]), state.NOT_CONFIGURED)


if __name__ == "__main__":
    unittest.main()
