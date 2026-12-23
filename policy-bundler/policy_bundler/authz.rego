# The one decision the gateway asks for: POST /v1/data/platform/authz/decision
package platform.authz

default allow := false

default known := false

default needs_approval := false

segment(value) := regex.replace(value, `[^A-Za-z0-9_]`, "_")

path := [
	segment(input.context.env),
	segment(input.subject.tenant),
	segment(input.subject.agent),
	sprintf("v%s", [segment(input.subject.version)]),
]

module := data.docket[path[0]][path[1]][path[2]][path[3]]

facts := data.platform_data.facts[path[0]][path[1]][path[2]][path[3]]

# Package names lose characters, so the exact names are compared too.
known if {
	facts.subject == {
		"tenant": input.subject.tenant,
		"agent": input.subject.agent,
		"version": input.subject.version,
	}
}

# The gateway fills all four context fields; a missing one must not switch a rule off.
complete if {
	is_boolean(input.context.tainted)
	is_number(input.context.batch_records)
	is_array(input.context.approval_ids)
}

allow if {
	known
	complete
	not facts.closed
	module.allow
}

needs_approval if {
	not allow
	known
	complete
	not facts.closed
	module.allow with input.context.approval_ids as [input.action.tool]
}

listed if input.action.tool in facts.tools

blocked_in_sandbox if input.action.tool in facts.sandbox_blocked

# The seven rules of docket. 6 (freeze) is not part of its Rego: the gateway asks docket.
violations contains {"rule": 1, "code": "not_in_force"} if {
	known
	facts.closed
}

violations contains {"rule": 1, "code": "tool_not_allowed"} if {
	known
	not facts.closed
	not listed
	not blocked_in_sandbox
}

violations contains {"rule": 1, "code": "missing_scope"} if {
	known
	some scope in facts.scopes
	not scope in input.subject.scopes
}

violations contains {"rule": 2, "code": "level2_write_without_approval"} if {
	known
	module.level2_write_without_approval
}

violations contains {"rule": 3, "code": "tainted_without_approval"} if {
	known
	module.tainted_without_approval
}

violations contains {"rule": 4, "code": "bulk_without_approval"} if {
	known
	module.bulk_without_approval
}

violations contains {"rule": 5, "code": "sandbox_production_tool"} if {
	known
	blocked_in_sandbox
}

violations contains {"rule": 7, "code": "outside_pilot_group"} if {
	known
	count(facts.pilot_groups) > 0
	not in_pilot_group
}

in_pilot_group if input.context.pilot_group in facts.pilot_groups

default policy_hash := null

policy_hash := facts.policy_hash if known

default revision := null

revision := data.platform_data.revision

decision := {
	"allow": allow,
	"known": known,
	"needs_approval": needs_approval,
	"violations": sort([v | some v in violations]),
	"policy_hash": policy_hash,
	"revision": revision,
}
