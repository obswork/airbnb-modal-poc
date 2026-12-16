"""Time limits and retention periods, in seconds."""

MINUTE, DAY = 60, 24 * 60 * 60
DEFAULT_TIMEOUT = 10 * MINUTE
TURN_TIMEOUT = 15 * MINUTE
SANDBOX_LIFETIME = DAY  # Modal's maximum.
AGENT_IMAGE_RETENTION = 30 * DAY  # Modal's default for a snapshot.
