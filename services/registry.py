"""Service registry: service threads register instances here by name.

Names: "poster" (Ad Poster), "alerts" (Trade Alerts), "deals" (Adurite Deals).
webui.server's generic /api/<name>/{start,stop,status,log} routes look up
services in this dict.
"""
registry = {}
