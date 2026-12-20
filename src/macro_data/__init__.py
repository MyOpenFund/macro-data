"""Official macroeconomic open data with full vintage history, for MyOpenFund."""

__version__ = "0.1.0.dev0"

# Version of the calendar and build rules that produce every row's known_at. A rule change that
# alters any known_at bumps it, so a rebuild publishes new keys instead of overwriting (spec §6.3).
RULE_VERSION = 1
