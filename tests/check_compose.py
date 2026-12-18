"""Run in CI with Docker Compose; validate both bot variants and gateway isolation."""
import json
import os
import subprocess


def load(path):
    env = dict(os.environ, BOT_TOKEN="0:CI_TEST_ONLY", TIKTOK_PROXY_ENABLED="true")
    return json.loads(subprocess.check_output(
        ["docker", "compose", "-f", path, "config", "--format", "json"], env=env, text=True
    ))


def main():
    base = load("compose.dokploy.yml")
    vpn = load("compose.dokploy.vpn.yml")
    gate = load("compose.vpn-gate.yml")
    assert base["volumes"] == vpn["volumes"]
    assert set(base["services"]) == set(vpn["services"]) == {"bot", "bgutil-provider"}
    assert base["services"]["bgutil-provider"] == vpn["services"]["bgutil-provider"]
    bot = vpn["services"]["bot"]
    assert vpn["networks"]["proxy"]["external"]
    assert vpn["networks"]["proxy"]["name"] == "teleview-proxy"
    assert bot["networks"]["default"]["gw_priority"] == 1
    assert "proxy" in bot["networks"] and "proxy" not in base["services"]["bot"]["networks"]
    for key in ("TIKTOK_PROXY_ENABLED", "TIKTOK_PROXY", "TIKTOK_PROXY_CHAT_IDS", "PROXY_TIMEOUT_SECONDS"):
        bot["environment"].pop(key)
    bot.pop("networks")
    base["services"]["bot"].pop("networks")
    assert bot == base["services"]["bot"], "VPN variant must retain production limits and settings"
    gateway = gate["services"]["vpngate"]
    assert set(gateway["networks"]) == {"proxy"}
    assert gate["networks"]["proxy"]["name"] == "teleview-proxy"
    assert not gateway.get("ports") and not gateway.get("privileged")
    assert gateway["environment"]["FIREWALL"] == "on"
    assert gateway["environment"]["HTTPPROXY_LOG"] == "off"
    assert gateway["volumes"][0]["read_only"]
    # Compose JSON can omit a false boolean in the normalized representation.
    assert gateway["volumes"][0].get("bind", {}).get("create_host_path", False) is False
    from pathlib import Path
    assert "create_host_path: false" in Path("compose.vpn-gate.yml").read_text()
    print("Compose topology and resource parity OK")


if __name__ == "__main__":
    main()
