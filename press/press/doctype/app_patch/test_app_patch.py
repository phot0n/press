# Copyright (c) 2024, Frappe and Contributors
# See license.txt

import json
from unittest.mock import Mock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.agent import Agent
from press.api.bench import apply_patch
from press.api.client import run_doc_method
from press.api.tests.test_client import sign_in_as
from press.press.doctype.agent_job.agent_job import AgentJob
from press.press.doctype.app.test_app import create_test_app
from press.press.doctype.app_patch.app_patch import AppPatch, validate_patch
from press.press.doctype.site.test_site import create_test_bench
from press.press.doctype.team.test_team import create_test_press_admin_team

GIT_DIFF = """diff --git a/erpnext/hooks.py b/erpnext/hooks.py
index 1234567..89abcde 100644
--- a/erpnext/hooks.py
+++ b/erpnext/hooks.py
@@ -1,3 +1,4 @@
 import frappe
+import json

 app_name = "erpnext"
"""

FORMAT_PATCH = """From 89abcde0123456789 Mon Sep 17 00:00:00 2001
From: Someone <someone@example.com>
Date: Mon, 10 Aug 2026 12:00:00 +0530
Subject: [PATCH] Fix the thing

---
 erpnext/hooks.py | 1 +
 1 file changed, 1 insertion(+)

diff --git a/erpnext/hooks.py b/erpnext/hooks.py
--- a/erpnext/hooks.py
+++ b/erpnext/hooks.py
@@ -1,3 +1,4 @@
 import frappe
+import json
"""

PLAIN_DIFF = """--- old/hooks.py\t2026-08-10 12:00:00
+++ new/hooks.py\t2026-08-10 12:01:00
@@ -1 +1,2 @@
 import frappe
+import json
"""

NEW_FILE_DIFF = """diff --git a/erpnext/new.py b/erpnext/new.py
new file mode 100644
--- /dev/null
+++ b/erpnext/new.py
@@ -0,0 +1,2 @@
+import frappe
+
"""

BINARY_DIFF = """diff --git a/logo.png b/logo.png
index 1234567..89abcde 100644
GIT binary patch
literal 273
zcmV+s0q*_XP)<h;3K|Lk000e1NJLTq000mG000mO0ssI2kdbIM00009a7bBm000XU
"""


class TestValidatePatch(FrappeTestCase):
	"""The response body a patch URL returns has to parse as a diff before it is stored."""

	def tearDown(self):
		frappe.db.rollback()

	def test_git_diff_is_accepted(self):
		validate_patch(GIT_DIFF)

	def test_format_patch_output_is_accepted(self):
		validate_patch(FORMAT_PATCH)

	def test_plain_unified_diff_without_git_headers_is_accepted(self):
		validate_patch(PLAIN_DIFF)

	def test_diff_adding_a_new_file_is_accepted(self):
		validate_patch(NEW_FILE_DIFF)

	def test_git_binary_patch_is_accepted(self):
		"""It carries no @@ hunk, so it has to be recognised on its own."""
		validate_patch(BINARY_DIFF)

	def test_cloud_metadata_document_is_refused(self):
		"""The body the pen test read off 169.254.169.254."""
		metadata = '{"instance-id": "i-0123456789", "region": "ap-south-1"}'

		with self.assertRaises(frappe.ValidationError) as caught:
			validate_patch(metadata)

		self.assertIn("does not look like a patch", str(caught.exception))

	def test_html_error_page_is_refused(self):
		with self.assertRaises(frappe.ValidationError):
			validate_patch("<html><body><h1>404 Not Found</h1></body></html>")

	def test_empty_body_is_refused(self):
		with self.assertRaises(frappe.ValidationError):
			validate_patch("")

	def test_file_header_without_a_hunk_is_refused(self):
		"""Prose that happens to open with a diff-looking line is not a diff."""
		with self.assertRaises(frappe.ValidationError):
			validate_patch("diff --git a/README.md b/README.md\nnothing follows\n")

	def test_hunk_header_mentioned_in_prose_is_refused(self):
		with self.assertRaises(frappe.ValidationError):
			validate_patch("The patch starts at @@ -1,3 +1,4 @@ and goes on\n")


@patch.object(AppPatch, "apply_patch", new=Mock())
class TestProcessPatchApp(FrappeTestCase):
	"""The patch status follows its agent job, so the dashboard can offer Apply Patch again."""

	def tearDown(self):
		frappe.db.rollback()

	def _create_patch_in_process(self) -> AppPatch:
		bench = create_test_bench()
		app, release = frappe.db.get_value(
			"Deploy Candidate App", {"parent": bench.candidate}, ["app", "release"]
		)
		return frappe.get_doc(
			{
				"doctype": "App Patch",
				"bench": bench.name,
				"group": bench.group,
				"app": app,
				"app_release": release,
				"team": frappe.db.get_value("Release Group", bench.group, "team"),
				"patch": GIT_DIFF,
				"filename": "fix.patch",
				"status": "In Process",
			}
		).insert()

	def _process(self, app_patch: AppPatch, job_status: str, revert: bool) -> str:
		agent_job = frappe.get_doc(
			{
				"doctype": "Agent Job",
				"status": job_status,
				"reference_name": app_patch.name,
				"request_data": json.dumps({"revert": revert}),
			}
		)
		AppPatch.process_patch_app(agent_job)
		return frappe.db.get_value("App Patch", app_patch.name, "status")

	def test_apply_that_never_reached_the_agent_marks_the_patch_failed(self):
		app_patch = self._create_patch_in_process()

		self.assertEqual(self._process(app_patch, "Delivery Failure", revert=False), "Failed")

	def test_revert_that_never_reached_the_agent_keeps_the_patch_applied(self):
		app_patch = self._create_patch_in_process()

		self.assertEqual(self._process(app_patch, "Delivery Failure", revert=True), "Applied")


NOT_A_FILE_NAME = "This is not a patch file name"
NOT_AN_APP_NAME = "A patch cannot be applied to an app of this name"
ANOTHER_TEAM = "belongs to another bench group or team"


@patch.object(AgentJob, "enqueue_http_request", new=Mock())
class TestAppPatchTarget(FrappeTestCase):
	"""A patch reaches the agent only with a plain file name, and only for a bench of its own team."""

	def setUp(self):
		super().setUp()
		self.team = create_test_press_admin_team()
		self.bench = create_test_bench(user=self.team.user)
		self.app = frappe.db.get_value("Deploy Candidate App", {"parent": self.bench.candidate}, "app")
		self.other_team = create_test_press_admin_team()
		self.other_bench = create_test_bench(user=self.other_team.user)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def _new_patch(self, **values) -> AppPatch:
		release = frappe.db.get_value("Bench App", {"parent": self.bench.name, "app": self.app}, "release")
		patch_values = {
			"doctype": "App Patch",
			"bench": self.bench.name,
			"group": self.bench.group,
			"app": self.app,
			"app_release": release,
			"team": self.team.name,
			"patch": GIT_DIFF,
			"filename": "fix.patch",
		}
		return frappe.get_doc({**patch_values, **values})

	def _apply_from_dashboard(self, **patch_config) -> list[str]:
		sign_in_as(self.team)
		patch_config = {"patch": GIT_DIFF, "filename": "fix.patch", **patch_config}
		return apply_patch(release_group=self.bench.group, app=self.app, patch_config=patch_config)

	def _run_from_dashboard(self, team, app_patch: AppPatch, method: str):
		sign_in_as(team)
		frappe.local.request = frappe._dict(method="POST", headers={})
		try:
			run_doc_method(dt="App Patch", dn=str(app_patch.name), method=method)
		finally:
			del frappe.local.request

	def test_patch_with_a_plain_file_name_is_sent_to_the_agent(self):
		filenames = (
			"12345.patch",
			"0001-Fix-the-thing.patch",
			"my_fix.v2.patch",
			"develop...fix-branch.patch",
			"develop...someuser:fix-branch.patch",
			"fix+v2.patch",
		)
		for filename in filenames:
			with self.subTest(filename=filename), patch.object(Agent, "patch_app") as patch_app:
				self._new_patch(filename=filename, patch=f"{GIT_DIFF}# {filename}\n").insert()

				self.assertEqual(patch_app.call_args.args[1]["filename"], filename)

	def test_file_name_that_is_not_a_plain_patch_name_is_refused(self):
		filenames = (
			"..",
			"../x.patch",
			"a/b.patch",
			"/tmp/fix.patch",
			"x;id.patch",
			"fix.patch; id",
			"$(id).patch",
			"`id`.patch",
			"x y.patch",
			"x'y.patch",
			"fïx.patch",
			".fix.patch",
			"-R.patch",
			"fix.patch\n",
			"fix.diff",
			"a" * 135 + ".patch",
		)
		with patch.object(Agent, "patch_app") as patch_app:
			for filename in filenames:
				with (
					self.subTest(filename=filename),
					self.assertRaisesRegex(frappe.ValidationError, NOT_A_FILE_NAME),
				):
					self._new_patch(filename=filename).insert()

		patch_app.assert_not_called()

	def test_patch_saved_with_another_file_name_is_not_applied_or_reverted(self):
		with patch.object(Agent, "patch_app"):
			app_patch = self._new_patch().insert()
		frappe.db.set_value("App Patch", app_patch.name, "filename", "fix.patch; id")
		app_patch.reload()

		with patch.object(Agent, "patch_app") as patch_app:
			for action in (app_patch.apply_patch, app_patch.revert_patch):
				with (
					self.subTest(action=action.__name__),
					self.assertRaisesRegex(frappe.ValidationError, NOT_A_FILE_NAME),
				):
					action()

		patch_app.assert_not_called()

	def test_dashboard_applies_a_patch_to_a_bench_of_the_bench_group(self):
		with patch.object(Agent, "patch_app") as patch_app:
			patches = self._apply_from_dashboard(patch_bench=self.bench.name)

		self.assertEqual(frappe.db.get_value("App Patch", patches[0], "bench"), self.bench.name)
		patch_app.assert_called_once()

	def test_dashboard_cannot_patch_a_bench_of_another_team(self):
		with (
			patch.object(Agent, "patch_app") as patch_app,
			self.assertRaisesRegex(frappe.ValidationError, "Select an active bench of this bench group"),
		):
			self._apply_from_dashboard(patch_bench=self.other_bench.name)

		patch_app.assert_not_called()
		self.assertFalse(frappe.db.exists("App Patch", {"bench": self.other_bench.name}))

	def test_patch_of_one_team_on_a_bench_of_another_team_is_refused(self):
		with (
			patch.object(Agent, "patch_app") as patch_app,
			self.assertRaisesRegex(frappe.ValidationError, ANOTHER_TEAM),
		):
			self._new_patch(bench=self.other_bench.name).insert()

		patch_app.assert_not_called()

	def test_patch_saved_for_a_bench_of_another_team_is_not_applied_or_reverted(self):
		with patch.object(Agent, "patch_app"):
			app_patch = self._new_patch().insert()
		frappe.db.set_value(
			"App Patch", app_patch.name, {"bench": self.other_bench.name, "group": self.other_bench.group}
		)
		app_patch.reload()

		with patch.object(Agent, "patch_app") as patch_app:
			for action in (app_patch.apply_patch, app_patch.revert_patch):
				with (
					self.subTest(action=action.__name__),
					self.assertRaisesRegex(frappe.ValidationError, ANOTHER_TEAM),
				):
					action()

		patch_app.assert_not_called()

	def test_patch_for_an_app_that_is_not_on_the_bench_is_refused(self):
		other_app = create_test_app("erpnext", "ERPNext")

		with self.assertRaisesRegex(frappe.ValidationError, "App erpnext is not on bench"):
			self._new_patch(app=other_app.name).insert()

	def test_patch_of_an_app_with_a_name_that_is_not_plain_is_not_applied_or_reverted(self):
		with patch.object(Agent, "patch_app"):
			app_patch = self._new_patch().insert()

		with patch.object(Agent, "patch_app") as patch_app:
			for app in ("frappe; id", "$(id)", "../frappe", "frappe/..", ".frappe", "-frappe", "frappe\n"):
				app_patch.app = app
				for action in (app_patch.apply_patch, app_patch.revert_patch):
					with (
						self.subTest(app=app, action=action.__name__),
						self.assertRaisesRegex(frappe.ValidationError, NOT_AN_APP_NAME),
					):
						action()

		patch_app.assert_not_called()

	def test_team_applies_and_reverts_its_own_patch_from_the_dashboard(self):
		with patch.object(Agent, "patch_app") as patch_app:
			app_patch = self._new_patch().insert()
			self._run_from_dashboard(self.team, app_patch, "revert_patch")
			self._run_from_dashboard(self.team, app_patch, "apply_patch")

		self.assertEqual([call.args[1]["revert"] for call in patch_app.call_args_list], [False, True, False])

	def test_team_cannot_apply_or_revert_a_patch_of_another_team_from_the_dashboard(self):
		with patch.object(Agent, "patch_app") as patch_app:
			app_patch = self._new_patch().insert()
			patch_app.reset_mock()
			for method in ("apply_patch", "revert_patch"):
				with (
					self.subTest(method=method),
					self.assertRaisesRegex(frappe.PermissionError, "Not permitted"),
				):
					self._run_from_dashboard(self.other_team, app_patch, method)

		patch_app.assert_not_called()
