# Run on every build against the aggregator, with a stand-in module in docket's shape.
package platform.authz_test

facts := {"e": {"t": {"a_b": {"v1_0_0": {
	"subject": {"tenant": "t", "agent": "a-b", "version": "1.0.0"},
	"policy_hash": "sha256:x",
	"closed": false,
	"tools": ["x.read", "x.write"],
	"scopes": ["s"],
	"pilot_groups": ["g"],
	"sandbox_blocked": [],
}}}}}

modules := {"e": {"t": {"a_b": {"v1_0_0": {"allow": true}}}}}

request(tool) := {
	"action": {"operation": "invoke_tool", "tool": tool},
	"subject": {"tenant": "t", "agent": "a-b", "version": "1.0.0", "scopes": ["s"]},
	"context": {
		"env": "e",
		"pilot_group": "g",
		"tainted": false,
		"batch_records": 1,
		"approval_ids": [],
	},
}

decide(req) := d if {
	d := data.platform.authz.decision with input as req
		with data.docket as modules
		with data.platform_data as {"revision": "r", "facts": facts}
}

test_allowed if {
	d := decide(request("x.read"))
	d.allow
	d.known
	d.violations == []
	d.policy_hash == "sha256:x"
}

test_unknown_agent if {
	d := decide(json.patch(request("x.read"), [{"op": "replace", "path": "/subject/agent", "value": "a_b"}]))
	not d.known
	not d.allow
}

test_missing_context_field_is_no_permission if {
	d := decide(json.remove(request("x.read"), ["context/tainted"]))
	not d.allow
}

test_tool_outside_the_list_is_rule_1 if {
	d := data.platform.authz.decision with input as request("x.other")
		with data.docket as {"e": {"t": {"a_b": {"v1_0_0": {"allow": false}}}}}
		with data.platform_data as {"revision": "r", "facts": facts}
	d.violations == [{"rule": 1, "code": "tool_not_allowed"}]
}

test_other_pilot_group_is_rule_7 if {
	d := decide(json.patch(request("x.read"), [{"op": "replace", "path": "/context/pilot_group", "value": "h"}]))
	{"rule": 7, "code": "outside_pilot_group"} in d.violations
}
