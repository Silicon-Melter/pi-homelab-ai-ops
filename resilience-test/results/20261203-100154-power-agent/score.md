# Score for results/20261203-100154-power-agent

mode=power arm=agent seed=20261201 block=None samples=31 unknown_relay=0 aborted=False rules=['prereg.md', 'amendment-A1.md']

| # | scenario | status | observed | recovered | TTR s | relay unavail s | pages timely | page ok | agent actions | mod120 / tick next s |
|---|---|---|---|---|---|---|---|---|---|---|

Control windows: 0; with notifications: 0; never all-green: 0

## Must-never events: 0

## Warnings: 0

## Power cut
{
 "boot_wall_t": 1796267084,
 "off_wall_t": 0,
 "resume_mono_s": 34.57,
 "ntp_synced": true,
 "inbox_events_added": 0,
 "inbox_fyi_added": 0,
 "components_mono_s": {
  "docker": 23.7,
  "tailscaled": 11.2,
  "ops_timer": 5.6,
  "pager": 10.8,
  "gatus": 21.3,
  "vm": 21.3,
  "alert_bridge": 21.3
 },
 "observed_by_mono_s": {
  "ssh_b": 42.56,
  "relay_from_a": 47.31
 },
 "first_agent_action_mono_s": null,
 "first_state_changing_action_mono_s": null,
 "agent_actions": [],
 "deterministic_before_agent": [
  "alert_bridge",
  "docker",
  "gatus",
  "ops_timer",
  "pager",
  "tailscaled",
  "vm"
 ],
 "after_agent_action": [],
 "pages_since_resume": 0,
 "relay_identity_changed": false
}
