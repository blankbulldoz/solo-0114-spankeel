"""Spankeel independent black-box verification package (stdlib only).

This package never imports the Spankeel application (`keel.*`). It talks to the
deployed system strictly over HTTP, records an append-only client timeline, and
re-derives truth from the two independent station journals.
"""

__version__ = "1.0.0"
EVIDENCE_SCHEMA = "spankeel.blackbox-evidence/v1"
