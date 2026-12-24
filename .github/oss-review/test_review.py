import unittest
from unittest.mock import patch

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

    def test_invalid_model_line_cannot_publish_a_clean_report(self) -> None:
        new = {"path": PATH, "line": 1, "severity": "high", "title": "Title", "detail": "Detail"}
        with self.assertRaisesRegex(ValueError, "valid path, added line"):
            review.reconcile(previous=[], findings=[new], patches={PATH: PATCH}, head=HEAD)

    def test_draft_and_stale_reports_never_show_a_rocket(self) -> None:
        clean = {**report(), "findings": []}
        self.assertIn("🚀", review.display(REPO, pull(), clean))
        self.assertIn("👍", review.display(REPO, pull(draft=True), clean))
        self.assertNotIn("🚀", review.display(REPO, pull(draft=True), clean))
        self.assertNotIn("🚀", review.display(REPO, pull(), {**clean, "stale": True}))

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
