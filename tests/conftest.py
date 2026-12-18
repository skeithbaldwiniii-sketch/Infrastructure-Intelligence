"""Deterministic service policy for regression tests."""

import json
import os


os.environ["INFRA_SERVICE_POLICY"] = json.dumps({
    "example-app.service": "active",
    "example-dns.service": "active",
    "example-agent.service": "active",
    "ssh.service": "active",
    "NetworkManager.service": "active",
    "lightdm.service": "inactive",
})
