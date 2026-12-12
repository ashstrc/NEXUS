"""Check the resolved Compose topology without printing its credential-bearing config."""

import os
import sys
from typing import Any


def check(config: dict[str, Any]) -> None:
    services = config["services"]
    assert set(services) == {
        "api",
        "web",
        "db",
        "redis",
        "migrate",
        "config",
        "scheduler",
        "worker",
    }
    expected_ports = {
        "api": (os.environ.get("NEXUS_API_PORT", "8766"), 8766),
        "web": (os.environ.get("NEXUS_WEB_PORT", "3001"), 8080),
    }
    for name, service in services.items():
        ports = service.get("ports", [])
        if name in expected_ports:
            published, target = expected_ports[name]
            assert len(ports) == 1
            assert ports[0]["host_ip"] == "127.0.0.1"
            assert ports[0]["published"] == published
            assert ports[0]["target"] == target
        else:
            assert not ports
        assert not service.get("privileged", False)
    assert config["networks"]["data"]["internal"]
    for service_name, volume_name in (("db", "postgres-data"), ("redis", "redis-data")):
        service = services[service_name]
        assert set(service["networks"]) == {"data"}
        assert any(
            volume["type"] == "volume" and volume["source"] == volume_name
            for volume in service["volumes"]
        )
        assert not config["volumes"][volume_name].get("external", False)
    assert set(services["web"]["networks"]) == {"edge"}
    assert set(services["api"]["networks"]) == {"data", "edge"}
    assert services["config"]["network_mode"] == "none"
    for name in ("api", "scheduler", "worker"):
        assert "NEXUS_POSTGRES_ADMIN_PASSWORD" not in services[name]["environment"]
        assert services[name]["read_only"] and services[name]["cap_drop"] == ["ALL"]
    for name in ("scheduler", "worker"):
        assert set(services[name]["networks"]) == {"data"}
    assert services["worker"]["deploy"]["replicas"] == 2


if __name__ == "__main__":
    import json

    check(json.load(sys.stdin))
    print("Compose topology, ports, volumes and privilege settings verified.")
