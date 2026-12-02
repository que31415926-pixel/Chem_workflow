import json
import os
import shutil
import tempfile
import unittest

from _util import run_tool

import deviations


class TestDeviations(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="opskit_dev_")
        self.reg = os.path.join(self.tmp, "deviations.jsonl")
        self.chain = os.path.join(self.tmp, ".deviations.chain")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def add(self, **kw):
        base = {"stage": "K9", "tier": "A", "rule_ref": "PLAN §1", "change": "c",
                "impact": "none", "science_changed": "false", "decided_by": "claude"}
        base.update(kw)
        args = ["add", "--file", self.reg]
        for k, v in base.items():
            args += ["--" + k.replace("_", "-"), v]
        return run_tool("deviations.py", *args)

    def validate(self):
        return run_tool("deviations.py", "validate", "--file", self.reg)

    def lines(self):
        with open(self.reg) as fh:
            return [json.loads(l) for l in fh]

    def test_add_ids_chain_and_validate(self):
        for i in range(3):
            rc, so, se = self.add(change="change %d" % i, status="active")
            self.assertEqual(rc, 0, se)
            self.assertEqual(so.strip(), "DR-K9-%04d" % (i + 1))
        rc, so, se = self.add(stage="Co1")
        self.assertEqual(so.strip(), "DR-Co1-0001")
        entries = self.lines()
        self.assertEqual(list(entries[0].keys()), deviations.FIELDS)
        self.assertTrue(entries[0]["ts_utc"].endswith("Z"))
        self.assertEqual(entries[3]["status"], "proposed")  # default
        self.assertTrue(os.path.exists(self.chain))
        rc, so, se = self.validate()
        self.assertEqual(rc, 0, so)
        self.assertIn("OK: 4 entries", so)

    def test_json_input(self):
        rc, so, se = run_tool("deviations.py", "add", "--file", self.reg, "--json", json.dumps({
            "stage": "K9", "tier": "B", "rule_ref": "PLAN §2", "change": "x", "quantified_impact": "0.01",
            "science_changed": False, "decided_by": "claude", "legacy_id": "DR-K9-01"}))
        self.assertEqual(rc, 0, se)
        rc, so, se = run_tool("deviations.py", "add", "--file", self.reg, "--json", json.dumps({
            "id": "DR-K9-0099", "stage": "K9", "tier": "B", "rule_ref": "r", "change": "x",
            "quantified_impact": "0", "science_changed": False, "decided_by": "claude"}))
        self.assertEqual(rc, 2)   # id is assigned automatically

    def test_tamper_detection(self):
        self.add(change="first", status="active")
        self.add(change="second", status="active")
        with open(self.reg) as fh:
            text = fh.read()
        with open(self.reg, "w") as fh:
            fh.write(text.replace('"first"', '"FIRST (edited)"'))
        rc, so, se = self.validate()
        self.assertEqual(rc, 1)
        self.assertIn("chain mismatch at line 1", so)
        # appending is refused while the register is invalid
        rc, so, se = self.add(change="third")
        self.assertEqual(rc, 1)
        self.assertIn("refusing", se)

    def test_hand_appended_and_deleted_lines(self):
        self.add(change="first")
        self.add(change="second")
        with open(self.reg) as fh:
            orig = fh.read()
        good = orig.splitlines()[-1].replace("DR-K9-0002", "DR-K9-0003")
        with open(self.reg, "a") as fh:
            fh.write(good + "\n")
        rc, so, _ = self.validate()
        self.assertEqual(rc, 1)
        self.assertIn("appended without", so)
        with open(self.reg, "w") as fh:
            fh.write(orig.splitlines(True)[0])
        rc, so, _ = self.validate()
        self.assertEqual(rc, 1)
        self.assertIn("deleted or truncated", so)

    def test_tier_rules(self):
        rc, so, se = self.add(tier="C", decided_by="claude", status="active")
        self.assertEqual(rc, 1)
        self.assertIn("tier C", se)
        rc, so, se = self.add(tier="A", science_changed="true")
        self.assertEqual(rc, 1)
        self.assertIn("science_changed", se)
        rc, so, se = self.add(tier="B", science_changed="true", status="active")
        self.assertEqual(rc, 1)
        self.assertIn("must be tier C", se)
        rc, so, se = self.add(tier="C", decided_by="claude", status="proposed")  # proposal ok
        self.assertEqual(rc, 0, se)
        rc, so, se = self.add(tier="B", decided_by="auto", status="active", supersedes="DR-K9-0001")
        self.assertEqual(rc, 1)
        self.assertIn("tier-C", se)
        rc, so, se = self.add(tier="C", decided_by="user", status="active", supersedes="DR-K9-0001")
        self.assertEqual(rc, 0, se)
        rc, so, se = self.add(supersedes="DR-K9-0042")
        self.assertEqual(rc, 1)
        self.assertIn("unknown", se)
        self.assertEqual(len(self.lines()), 2)   # refused entries were not written
        self.assertEqual(self.validate()[0], 0)

    def test_validate_catches_rule_violation_written_by_hand(self):
        # build a register by hand with a valid chain but a forbidden combination
        e = {"id": "DR-K9-0001", "ts_utc": "2026-01-01T00:00:00Z", "stage": "K9", "tier": "A",
             "rule_ref": "r", "change": "c", "quantified_impact": "q", "science_changed": True,
             "decided_by": "auto", "status": "active", "supersedes": []}
        line = deviations.serialize(e)
        with open(self.reg, "w") as fh:
            fh.write(line + "\n")
        with open(self.chain, "w") as fh:
            fh.write("1 %s\n" % deviations.next_hash(deviations.GENESIS, line))
        rc, so, _ = self.validate()
        self.assertEqual(rc, 1)
        self.assertIn("science_changed=true must be tier C", so)

    def test_effective_view(self):
        self.add(rule_ref="PLAN §3", change="old rule tweak", status="active")          # 0001
        self.add(rule_ref="PLAN §3", change="new rule tweak", status="active",
                 supersedes="DR-K9-0001")                                               # 0002
        self.add(rule_ref="PLAN §4", tier="B", change="proposal", status="proposed")   # 0003
        self.add(rule_ref="PLAN §4", tier="B", change="approve 0003", status="active",
                 decided_by="auto", supersedes="DR-K9-0003")                            # 0004
        self.add(rule_ref="PLAN §5", change="idea", status="proposed")                 # 0005
        self.add(rule_ref="PLAN §5", change="reject idea", status="rejected",
                 supersedes="DR-K9-0005")                                               # 0006
        rc, md, se = run_tool("deviations.py", "effective", "--file", self.reg, "--stage", "K9")
        self.assertEqual(rc, 0, se)
        active_part, closed_part = md.split("## 已被取代 / 已拒绝")
        self.assertIn("### PLAN §3", active_part)
        self.assertIn("**DR-K9-0002**", active_part)
        self.assertNotIn("**DR-K9-0001**", active_part)
        self.assertIn("取代 DR-K9-0001", active_part)
        self.assertIn("DR-K9-0001（PLAN §3）：old rule tweak -- 被 DR-K9-0002 取代", closed_part)
        self.assertIn("**DR-K9-0004**", active_part)
        self.assertIn("DR-K9-0003", closed_part)
        self.assertIn("被 DR-K9-0006 拒绝", closed_part)
        self.assertIn("待定（proposed）：0 条", md)

    def test_approval_carries_out_proposal(self):
        self.add(change="base", status="active")                                        # 0001
        self.add(tier="B", change="replace base", status="proposed", supersedes="DR-K9-0001")  # 0002
        eff = deviations.effective_status(self.lines())
        self.assertEqual(eff["DR-K9-0001"]["status"], "active")   # proposal alone changes nothing
        self.add(tier="B", change="approve", status="active", decided_by="auto",
                 supersedes="DR-K9-0002")                                               # 0003
        eff = deviations.effective_status(self.lines())
        self.assertEqual(eff["DR-K9-0001"], {"status": "superseded", "by": "DR-K9-0003"})
        self.assertEqual(eff["DR-K9-0002"], {"status": "superseded", "by": "DR-K9-0003"})

    def test_rejected_may_only_target_proposals(self):
        self.add(change="base", status="active")
        rc, so, se = self.add(change="revoke", status="rejected", supersedes="DR-K9-0001")
        self.assertEqual(rc, 1)

    def test_pending(self):
        self.add(tier="A", change="resource tweak")
        self.add(tier="B", change="soft one")
        self.add(tier="C", change="science one", decided_by="claude")
        ts_b = self.lines()[1]["ts_utc"]
        now_dt = deviations.parse_ts(ts_b) + 2 * 3600
        import datetime
        now = datetime.datetime.fromtimestamp(now_dt, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        rc, so, se = run_tool("deviations.py", "pending", "--file", self.reg, "--json",
                              "--soft-timeout-h", "12", "--now", now)
        self.assertEqual(rc, 0, se)
        rows = json.loads(so)["pending"]
        self.assertEqual([r["tier"] for r in rows], ["C", "B", "A"])
        self.assertAlmostEqual(rows[1]["remaining_h"], 10.0, places=2)
        rc, so, se = run_tool("deviations.py", "pending", "--file", self.reg, "--json")
        rows = json.loads(so)["pending"]
        self.assertIsNone(rows[1]["remaining_h"])   # no built-in timeout
        rc, so, se = run_tool("deviations.py", "pending", "--file", self.reg,
                              "--soft-timeout-h", "1", "--now", now)
        self.assertIn("已超过时限", so)


    def test_cascade_cannot_bypass_tier_c(self):
        # reviewer S1-1: user's tier-C decision, then proposal + approval by Claude
        rc, so, se = self.add(tier="C", science_changed="true", decided_by="user", status="active")  # 0001
        self.assertEqual(rc, 0, se)
        rc, so, se = self.add(tier="B", decided_by="claude", status="proposed", supersedes="DR-K9-0001")
        self.assertEqual(rc, 1)
        self.assertIn("must itself be tier C", se)
        rc, so, se = self.add(tier="C", decided_by="claude", status="proposed", supersedes="DR-K9-0001")  # 0002
        self.assertEqual(rc, 0, se)
        rc, so, se = self.add(tier="A", decided_by="claude", status="active", supersedes="DR-K9-0002")
        self.assertEqual(rc, 1)
        self.assertIn("tier-C", se)
        # cascade through an already-replaced entry: C1 <- A2(user) <- A3(claude) is refused
        rc, so, se = self.add(tier="C", decided_by="user", status="active", supersedes="DR-K9-0002")  # 0003
        self.assertEqual(rc, 0, se)
        rc, so, se = self.add(tier="A", decided_by="claude", status="active", supersedes="DR-K9-0003")
        self.assertEqual(rc, 1)
        self.assertIn("by cascade", se)
        self.assertEqual(self.validate()[0], 0)

    def test_hand_written_cascade_bypass_caught_by_validate(self):
        rows = [
            {"id": "DR-K9-0001", "tier": "C", "science_changed": True, "decided_by": "user",
             "status": "active", "supersedes": []},
            {"id": "DR-K9-0002", "tier": "B", "science_changed": False, "decided_by": "claude",
             "status": "proposed", "supersedes": ["DR-K9-0001"]},
            {"id": "DR-K9-0003", "tier": "A", "science_changed": False, "decided_by": "claude",
             "status": "active", "supersedes": ["DR-K9-0002"]},
        ]
        h = deviations.GENESIS
        with open(self.reg, "w") as fh, open(self.chain, "w") as ch:
            for i, r in enumerate(rows, 1):
                e = dict(r, ts_utc="2026-01-01T00:00:0%dZ" % i, stage="K9", rule_ref="r", change="c",
                         quantified_impact="q")
                line = deviations.serialize(e)
                h = deviations.next_hash(h, line)
                fh.write(line + "\n")
                ch.write("%d %s\n" % (i, h))
        rc, so, _ = self.validate()
        self.assertEqual(rc, 1)
        self.assertIn("must itself be tier C", so)
        self.assertIn("tier-C", so)

    def test_approval_cannot_downgrade(self):
        self.add(tier="B", change="soft proposal", status="proposed")              # 0001
        rc, so, se = self.add(tier="A", decided_by="auto", status="active", supersedes="DR-K9-0001")
        self.assertEqual(rc, 1)
        self.assertIn("lower tier", se)

    def test_optional_fields_in_effective_view(self):
        rc, so, se = self.add(status="active", rule_ref="PLAN §7", legacy_id="DR-K9-01",
                              direction="conservative", first_result_seen_at="2026-01-02T03:04:05Z",
                              source_ref="meeting notes 2026-01-02")
        self.assertEqual(rc, 0, se)
        e = self.lines()[0]
        self.assertEqual(list(e.keys()), deviations.FIELDS + deviations.OPTIONAL_FIELDS)
        rc, md, se = run_tool("deviations.py", "effective", "--file", self.reg)
        self.assertIn("历史编号：DR-K9-01", md)
        self.assertIn("方向：conservative", md)
        self.assertIn("首次看到结果：2026-01-02T03:04:05Z", md)
        self.assertIn("出处：meeting notes 2026-01-02", md)
        rc, so, se = self.add(legacy_id="DR-K9-01")
        self.assertEqual(rc, 1)
        rc, so, se = self.add(first_result_seen_at="yesterday")
        self.assertEqual(rc, 2)

    def test_external_anchor(self):
        self.add(change="one")
        self.add(change="two")
        rc, so, se = self.add(change="three")
        self.assertIn("commit and push", se)
        head = [l for l in se.splitlines() if "chain head" in l][0].split("chain head ")[1].split()[0]
        rc, so, _ = run_tool("deviations.py", "validate", "--file", self.reg, "--expect-head", head[:16],
                             "--min-entries", "3")
        self.assertEqual(rc, 0, so)
        # truncate register and chain together: the plain chain check passes ...
        for path in (self.reg, self.chain):
            with open(path) as fh:
                keep = fh.readlines()[:-1]
            with open(path, "w") as fh:
                fh.writelines(keep)
        self.assertEqual(self.validate()[0], 0)
        # ... but the external anchors catch it
        rc, so, _ = run_tool("deviations.py", "validate", "--file", self.reg, "--expect-head", head)
        self.assertEqual(rc, 1)
        self.assertIn("anchored chain head", so)
        rc, so, _ = run_tool("deviations.py", "validate", "--file", self.reg, "--min-entries", "3")
        self.assertEqual(rc, 1)

    def test_add_refuses_when_chain_missing(self):
        self.add(change="one")
        os.remove(self.chain)
        rc, so, se = self.add(change="two")
        self.assertEqual(rc, 1)
        self.assertIn("chain file", se)
        self.assertFalse(os.path.exists(self.chain))


    def test_json_unknown_fields_rejected(self):
        rc, so, se = run_tool("deviations.py", "add", "--file", self.reg, "--json", json.dumps({
            "stage": "K9", "tier": "A", "rule_ref": "r", "change": "x", "quantified_impact": "0",
            "science_changed": False, "decided_by": "claude", "orig_ts": "2026-01-01T00:00:00Z",
            "source": {"path": "p", "lines": "1-2"}}))
        self.assertEqual(rc, 2)
        self.assertIn("orig_ts", se)
        self.assertIn("source", se)
        self.assertIn("supported fields", se)
        self.assertIn("legacy_id", se)
        self.assertFalse(os.path.exists(self.reg) and os.path.getsize(self.reg))


if __name__ == "__main__":
    unittest.main()
