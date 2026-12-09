"""Cancelling and pausing a task whose source has moved on since it was refined or approved.

The case behind it: ./factory cancel F003 answered "Identity drift invalidated reviews and approvals" and
left the task open, because the identity check ran before the command did.
"""
import unittest

import test_factory as legacy
import test_fast_flow as fast


class CancelTest(fast.FastFlow):
    def drift(self):
        (self.root / legacy.PROD_PATH).write_text("the owner's later work\n")

    def test_a_task_whose_source_changed_can_be_cancelled_without_a_new_baseline(self):
        self.registered()
        self.drift()
        code, output = self.cli("cancel", "F001")
        state = self.state()
        self.assertEqual((code, state["stage"], state["resume_stage"]), (0, "CANCELLED", "REFINED"), output)
        self.assertIn("[FACTORY] CANCELLED · Requested from terminal", output)
        self.assertNotIn("Identity drift", output + self.err.getvalue())
        self.assertEqual((self.providers.seen, self.model_questions), ([], []), "no model, no question")

    def test_a_task_whose_source_changed_can_be_paused(self):
        self.registered()
        self.drift()
        code, _ = self.cli("pause", "F001")
        self.assertEqual((code, self.state()["stage"], self.state()["resume_stage"]), (0, "PAUSED", "REFINED"))

    def test_the_change_is_still_found_when_the_cancelled_task_is_taken_up_again(self):
        self.registered()
        self.drift()
        self.ok("cancel", "F001")
        code, _ = self.cli("resume", "F001")
        state = self.state()
        self.assertEqual((code, state["stage"], state["resume_stage"]), (1, "BLOCKED", "REFINED"))
        self.assertEqual((state["approvals"], self.providers.seen), ({}, []), "nothing approved, nothing called")

    def test_a_completed_task_is_still_not_cancelled(self):
        self.completed()
        code, _ = self.cli("cancel", "F001")
        self.assertEqual((code, self.state()["stage"]), (1, "COMPLETED"))
        self.assertIn("Task already completed", self.err.getvalue())


if __name__ == "__main__":
    unittest.main()
