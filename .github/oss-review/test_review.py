import base64
import json
import unittest
from unittest.mock import mock_open, patch

import review

REPO = "Uthana/uthana-mcp"
BASE, HEAD, OLD = "a" * 40, "b" * 40, "c" * 40
PATCH = "@@ -1,2 +1,3 @@\n line\n+fixed\n line"
PATH = "src/client.py"


def finding(*, number: int = 1, head: str = OLD) -> review.Finding:
    return review.Finding(
        id=number,
        path=PATH,
        line=2,
        severity="high",
        head=head,
        title="Guard the value",
        detail="The empty result otherwise fails.",
        resolved=None,
    )


def report() -> review.Report:
    return review.Report(base=BASE, head=HEAD, request=3, stale=False, findings=[finding(), finding(number=2)])


def pull(*, draft: bool = False, head: str = HEAD) -> dict[str, object]:
    return {"head": {"sha": head}, "base": {"sha": BASE}, "state": "open", "draft": draft}


class FindingTests(unittest.TestCase):
    def test_no_new_findings_keeps_older_thread_open_and_anchored(self) -> None:
        earlier = finding()
        result = review.reconcile(previous=[earlier], findings=[], patches={PATH: PATCH}, head=HEAD)
        self.assertEqual(result, [earlier])
        text = review.display(REPO, pull(), {**report(), "findings": result})
        self.assertIn(f"/blob/{OLD}/{PATH}#L2", text)
        self.assertNotIn("🚀", text)

    def test_rerun_reuses_id_and_keeps_other_findings(self) -> None:
        earlier, other = finding(), finding(number=2)
        new = {
            "path": PATH,
            "line": 2,
            "severity": "high",
            "title": "Guard the missing value",
            "detail": "Still fails.",
            "previous_id": 1,
        }
        actual = review.reconcile(previous=[earlier, other], findings=[new], patches={PATH: PATCH}, head=HEAD)
        self.assertEqual(
            [(item["id"], item["head"], item["resolved"]) for item in actual], [(1, HEAD, None), (2, OLD, None)]
        )

    def test_full_history_round_trip_keeps_open_ids_and_allocates_above_resolved_ids(self) -> None:
        earlier = [{**finding(number=i), "resolved": HEAD if i not in (3, 17) else None} for i in range(1, 21)]
        original = {**report(), "findings": earlier}
        marker = review.REPORT_MARKER + base64.b64encode(json.dumps(original).encode()).decode() + " -->"
        comment = {"body": marker, "user": {"id": review.ACTIONS_BOT_ID}, "id": 7}
        new = {"path": PATH, "line": 2, "severity": "high", "title": "New", "detail": "Detail"}
        with patch.object(review, "pages", return_value=[comment]):
            _, old = review.report_comment(REPO, 62)
            comment["body"] = review.display(REPO, pull(), old)
            _, compact = review.report_comment(REPO, 62)
        self.assertEqual(compact["findings"], [finding(number=3), finding(number=17)])
        self.assertIn("Resolved findings: 1–2, 4–16, 18–20", comment["body"])
        self.assertIn("**20** Guard the value", comment["body"])
        self.assertNotIn("🚀", comment["body"])
        with patch.object(review, "pr_data", return_value=pull()), patch.object(
            review, "report_comment", return_value=(7, compact)
        ), patch.object(review, "comparison", return_value={PATH: PATCH}), patch.object(
            review, "collect_context", return_value={}
        ), patch.object(review, "request_findings", return_value=[new]), patch.object(
            review, "persist"
        ) as publish, patch.object(review, "react"), patch.dict(
            review.os.environ, {"GITHUB_STEP_SUMMARY": "summary"}
        ), patch.object(review.Path, "open", mock_open()):
            review.run_review(REPO, 62, request_id=4)
        self.assertEqual([item["id"] for item in publish.call_args.kwargs["report"]["findings"]], [3, 17, 21])

        self.assertEqual(
            publish.call_args.kwargs["report"]["resolutions"]["20"], {"title": "Guard the value", "verified": HEAD}
        )
        self.assertIn(f"https://github.com/{REPO}/commit/{HEAD}", comment["body"])

    def test_new_verifications_must_be_published_before_eviction(self) -> None:
        verified = [{**item, "resolved": HEAD} for item in report()["findings"]]
        batch = {**report(), "findings": verified}
        limit = len(review.display(REPO, pull(), batch)) - 1
        with patch.object(review, "COMMENT_LIMIT_CHARACTERS", limit), patch.object(review, "github") as github:
            with self.assertRaisesRegex(ValueError, "size limit"):
                review.persist(REPO, 62, pr=pull(), report=batch, comment_id=7)
        github.assert_not_called()

    def test_history_yields_space_to_open_findings(self) -> None:
        titles = {str(i): {"title": "x" * 700, "verified": HEAD} for i in range(3, 65)}
        text = review.display(REPO, pull(), {**report(), "last_id": 64, "resolutions": titles})
        self.assertIn("comment edit history", text)
        self.assertIn("**64**", text)
        self.assertEqual(text.count("🔴"), 2)
        self.assertLessEqual(len(text), review.COMMENT_LIMIT_CHARACTERS)

    def test_all_resolved_history_keeps_the_last_id_on_refresh(self) -> None:
        resolved = {**report(), "last_id": 150, "findings": []}
        text = review.display(REPO, pull(), resolved)
        self.assertIn("Resolved findings: 1–150", text)
        self.assertIn("🚀", text)
        self.assertNotIn("🚀", review.display(REPO, pull(), {**resolved, "stale": True}))

    def test_only_single_run_is_limited_to_twenty(self) -> None:
        item = {"path": PATH, "line": 2, "severity": "high", "title": "New", "detail": "Detail"}
        result = review.reconcile(previous=[finding()], findings=[item] * 20, patches={PATH: PATCH}, head=HEAD)
        self.assertEqual(len(result), 21)
        self.assertEqual(review.display(REPO, pull(), {**report(), "findings": result}).count("🔴"), 21)
        with self.assertRaisesRegex(ValueError, "too many review findings"):
            review.reconcile(previous=[], findings=[item] * 21, patches={PATH: PATCH}, head=HEAD)

    def test_open_report_that_cannot_fit_fails_without_publishing(self) -> None:
        large = [{**finding(number=i), "detail": "x" * 700} for i in range(1, 51)]
        with patch.object(review, "github") as github, self.assertRaisesRegex(ValueError, "size limit"):
            review.persist(REPO, 62, pr=pull(), report={**report(), "findings": large}, comment_id=7)
        github.assert_not_called()

    def test_prompt_lists_only_valid_anchors(self) -> None:
        with patch.dict(review.os.environ, {"OPENAI_API_KEY": "test"}), patch.object(review, "urlopen") as send:
            send.side_effect = TimeoutError
            with self.assertRaises(TimeoutError):
                review.request_findings(patches={PATH: PATCH}, context={}, earlier=[])
        payload = json.loads(send.call_args.args[0].data)
        self.assertEqual(json.loads(payload["input"])["added_lines"], {PATH: [2]})
        self.assertIn(str(review.MAX_TEXT_CHARACTERS), payload["instructions"])

    def test_overlong_detail_is_identified_without_logging_model_output(self) -> None:
        new = {**finding(), "detail": "private" * 101}
        with self.assertRaisesRegex(ValueError, "invalid detail") as failure:
            review.reconcile(previous=[], findings=[new], patches={PATH: PATCH}, head=HEAD)
        self.assertNotIn("private", str(failure.exception))

    def test_invalid_model_line_cannot_publish_a_clean_report(self) -> None:
        new = {"path": PATH, "line": 1, "severity": "high", "title": "Title", "detail": "Detail"}
        with self.assertRaisesRegex(ValueError, "valid added line"):
            review.reconcile(previous=[], findings=[new], patches={PATH: PATCH}, head=HEAD)

    def test_draft_and_stale_reports_never_show_a_rocket(self) -> None:
        clean = {**report(), "findings": []}
        self.assertIn("🚀", review.display(REPO, pull(), clean))
        self.assertIn("👍", review.display(REPO, pull(draft=True), clean))
        self.assertNotIn("🚀", review.display(REPO, pull(draft=True), clean))
        self.assertNotIn("🚀", review.display(REPO, pull(), {**clean, "stale": True}))

    def test_unpaired_surrogates_remain_escaped_in_public_reports(self) -> None:
        item = {**finding(), "title": "Bad \ud800", "detail": "Test \udfff"}
        text = review.display(REPO, pull(), {**report(), "findings": [item]})
        self.assertIn(rb"Bad \ud800", text.encode())
        self.assertIn(rb"Test \udfff", text.encode())
        marker = text.splitlines()[0].split()[2]
        self.assertEqual(json.loads(base64.b64decode(marker))["findings"], [item])

    def test_public_text_does_not_render_mentions_or_html(self) -> None:
        item = {**finding(), "title": "@other [link] <details>"}
        text = review.display(REPO, pull(), {**report(), "findings": [item]})
        self.assertIn("&#64;other &#91;link&#93; &lt;details&gt;", text)


class WorkflowTests(unittest.TestCase):
    def test_writer_verification_resolves_only_named_findings(self) -> None:
        existing = (7, report())
        with patch.object(review, "pr_data", return_value=pull()), patch.object(
            review, "report_comment", return_value=existing
        ), patch.object(review, "persist") as publish:
            review.resolve(REPO, 62, head=HEAD, base=BASE, ids={1})
        verified = publish.call_args.kwargs["report"]["findings"]
        self.assertEqual([(item["id"], item["resolved"]) for item in verified], [(1, HEAD), (2, None)])
        self.assertEqual(publish.call_args.kwargs["comment_id"], 7)

    def test_replay_and_unknown_resolution_after_compaction(self) -> None:
        current = {**report(), "last_id": 3, "findings": [finding(number=2, head=HEAD)]}
        with patch.object(review, "pr_data", return_value=pull()), patch.object(
            review, "report_comment", return_value=(7, current)
        ), patch.object(review, "persist") as publish:
            review.resolve(REPO, 62, head=HEAD, base=BASE, ids={1, 3})
            for invalid in ({0}, {1, 4}, {2, 3}):
                with self.assertRaises(ValueError):
                    review.resolve(REPO, 62, head=HEAD, base=BASE, ids=invalid)
        publish.assert_not_called()

    def test_changed_revision_cannot_publish_verification(self) -> None:
        with patch.object(review, "pr_data", side_effect=[pull(), pull(head=OLD)]), patch.object(
            review, "report_comment", return_value=(7, report())
        ), patch.object(review, "persist") as publish:
            with self.assertRaisesRegex(ValueError, "PR changed"):
                review.resolve(REPO, 62, head=HEAD, base=BASE, ids={1})
        publish.assert_not_called()

    def test_base_or_head_update_clears_review_readiness(self) -> None:
        for changed in (pull(head=OLD), {**pull(), "base": {"sha": OLD}}):
            with self.subTest(changed=changed), patch.object(review, "pr_data", return_value=changed), patch.object(
                review, "report_comment", return_value=(7, report())
            ), patch.object(review, "persist") as publish:
                review.refresh_status(REPO, 62)
            self.assertTrue(publish.call_args.kwargs["report"]["stale"])

    def test_changed_report_cannot_be_overwritten_by_stale_update(self) -> None:
        newer = {**report(), "request": 4}
        with patch.object(review, "pr_data", return_value=pull(head=OLD)), patch.object(
            review, "report_comment", side_effect=[(7, report()), (7, newer)]
        ), patch.object(review, "persist") as publish:
            review.refresh_status(REPO, 62)
        publish.assert_not_called()

    def test_read_only_user_cannot_resolve_a_finding(self) -> None:
        comment = {
            "user": {"type": "User", "login": "reader"},
            "body": f"/codex resolve {HEAD} {BASE} 1",
            "created_at": "time",
            "updated_at": "time",
        }
        with patch.object(review, "github", side_effect=[comment, {"permission": "read"}]), patch.object(
            review, "resolve"
        ) as resolve:
            with self.assertRaisesRegex(ValueError, "write access"):
                review.issue_request(REPO, {"comment": {"id": 8}, "issue": {"number": 62}})
        resolve.assert_not_called()


if __name__ == "__main__":
    unittest.main()
