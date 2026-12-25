# Copyright (c) 2026, Frappe and Contributors
# See license.txt
from unittest.mock import Mock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.agent import Agent, check_sql_names
from press.api.client import run_doc_method
from press.api.tests.test_client import sign_in_as
from press.press.doctype.agent_job.agent_job import AgentJob
from press.press.doctype.site.site import Site
from press.press.doctype.site.test_site import create_test_site
from press.press.doctype.team.test_team import create_test_press_admin_team

NOT_A_NAME = "This is not a table or column name"
OTHER_CHARACTERS = (
	"tabUser'; id; '",
	"tabUser`",
	'tabUser"',
	"tabUser$(id)",
	"tabUser\\",
	"tabUser;",
	"tabUser\n",
	"tabUser\t",
	" tabUser",
	"-tabUser",
	"tab.User",
	"",
	"a" * 65,
)


class TestTableAndColumnNames(FrappeTestCase):
	def test_names_of_frappe_tables_are_accepted(self):
		names = ["tabSales Invoice", "__Auth", "tabE-Invoice Log", "tabKundenübersicht", "a" * 64]

		self.assertEqual(check_sql_names(names), names)

	def test_name_with_characters_outside_a_frappe_name_is_refused(self):
		for name in OTHER_CHARACTERS:
			with self.subTest(name=name), self.assertRaisesRegex(frappe.ValidationError, NOT_A_NAME):
				check_sql_names(["tabUser", name])

	def test_anything_other_than_a_list_of_strings_is_refused(self):
		for names in ("tabUser", [["tabUser"]], [None], {"tabUser": 1}, 5):
			with self.subTest(names=names), self.assertRaisesRegex(frappe.ValidationError, NOT_A_NAME):
				check_sql_names(names)


@patch.object(AgentJob, "enqueue_http_request", new=Mock())
@patch("press.press.doctype.site.site._change_dns_record", new=Mock())
class TestOptimizeTables(FrappeTestCase):
	"""The agent puts table and column names into SQL, so it is sent only plain names."""

	def setUp(self):
		self.team = create_test_press_admin_team()
		self.site = create_test_site(team=self.team.name)
		sign_in_as(self.team)
		frappe.local.request = frappe._dict(method="POST", headers={})
		self.addCleanup(delattr, frappe.local, "request")

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def _run_from_dashboard(self, method: str, args: dict):
		return run_doc_method(dt="Site", dn=self.site.name, method=method, args=args)

	def test_table_picked_in_the_dashboard_is_sent_to_the_agent(self):
		with patch.object(Agent, "create_agent_job", return_value=frappe._dict(name="job-1")) as create:
			self._run_from_dashboard("optimize_tables", {"tables": ["tabSales Invoice"]})

		create.assert_called_once_with(
			"Optimize Tables",
			f"benches/{self.site.bench}/sites/{self.site.name}/optimize",
			data={"tables": ["tabSales Invoice"]},
			bench=self.site.bench,
			site=self.site.name,
		)

	def test_no_table_lets_the_agent_pick_the_tables(self):
		with patch.object(Agent, "create_agent_job", return_value=frappe._dict(name="job-1")) as create:
			self._run_from_dashboard("optimize_tables", {"tables": []})
			Site("Site", self.site.name).optimize_tables()

		self.assertEqual([call.kwargs["data"] for call in create.call_args_list], [{"tables": []}] * 2)

	def test_optimize_with_a_table_name_of_other_characters_is_refused(self):
		with patch.object(Agent, "create_agent_job") as create:
			for name in OTHER_CHARACTERS:
				with self.subTest(name=name), self.assertRaisesRegex(frappe.ValidationError, NOT_A_NAME):
					self._run_from_dashboard("optimize_tables", {"tables": ["tabUser", name]})

		create.assert_not_called()

	def test_index_on_a_plain_table_and_column_is_sent_to_the_agent(self):
		with patch.object(Agent, "create_agent_job", return_value=frappe._dict(name="job-1")) as create:
			self._run_from_dashboard(
				"add_database_index", {"table": "tabSales Invoice", "column": "customer"}
			)

		self.assertEqual(create.call_args.args[2], {"doctype": "Sales Invoice", "columns": ["customer"]})

	def test_index_on_a_table_or_column_name_of_other_characters_is_refused(self):
		with patch.object(Agent, "create_agent_job") as create:
			for args in (
				{"table": "tabUser", "column": "email'; id; '"},
				{"table": "tabUser`", "column": "email"},
			):
				with self.subTest(args=args), self.assertRaisesRegex(frappe.ValidationError, NOT_A_NAME):
					self._run_from_dashboard("add_database_index", args)

		create.assert_not_called()
