# doors/: what each door serves

rivia_registry is Rivia's door (/rivia/v1/mcp, her tool registry); rivia_admin is the Hub door (/hub/v1/mcp).
rivia_phone_paths and the rivia_*_app modules are the phone app's plain HTTP routes under /phone/v1/
(ping, turn, turn/notifications_note, turn/presence, connectors/confirm, connectors/taint, connector_rules, blueprints, the layer cards and editors). rivia_server.py mounts them; they call into core/, body/, mind/ and memory/.
