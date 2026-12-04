"""Shift handover (交班截点) domain logic.

The desk side owns the registered handover request and the frozen list that is
returned by number.  The station side owns the first durable cut point, which
bounds the impression evidence.  Both sides persist their facts in their own
SQLite databases and coordinate over HTTP.
"""
