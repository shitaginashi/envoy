schema:
  name: "envoy_ledger_guardrails"
  version: "0.1.0-soft"
  status: "exploratory"

guardrails:
  rolling_24h_cap:
    default_max_posts: 6
    per_surface_max:
      BS: 6
      MA: 6
  cooldown:
    min_interval_minutes: 90 # floor between consecutive dispatches on same surface
  cluster_saturation:
    max_posts_per_cluster_window: 1
    window_hours: 12

runtime_state:
  last_updated_utc: null
  dispatches: []
  # Example entry once live:
  # - item_id: "yuggoth_chamber_01"
  #   surface: "BS"
  #   cluster_key: "x_mythos:yuggoth"
  #   dispatched_at_utc: "2026-11-27T12:00:00Z"
  #   pressure_at_fire: 0.84
  #   outcome: "dispatched" # dispatched | held_cooldown | held_quota | expired_ttl | failed

errata: []
# Example entry:
# - at_utc: "2026-11-27T12:15:00Z"
#   item_id: "crown_02"
#   surface: "BS"
#   reason: "cooldown_active"
#   action: "hold_in_depot"

sudo mkdir -p ~/netplan-backup && sudo mv /etc/netplan/*.yaml ~/netplan-backup/
