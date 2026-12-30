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
    for key in ("TIKTOK_PROXY_ENABLED", "TIKTOK_PROXY", "TIKTOK_PROXY_CHAT_IDS", "REDDIT_PROXY_ENABLED", "REDDIT_PROXY", "REDDIT_DIRECT_SG_ENABLED", "PROXY_TIMEOUT_SECONDS"):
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
    assert set(gate["services"]) == {"vpngate", "vpn-manager"}
    assert gateway["restart"] == "unless-stopped"
    assert gateway["environment"]["HEALTH_RESTART_VPN"] == "on"
    assert gateway["environment"]["HEALTH_SERVER_ADDRESS"] == "127.0.0.1:9999"
    gw_mounts = {v["target"]: v for v in gateway["volumes"]}
    assert gw_mounts["/managed-config"]["source"] == "vpn-config"
    assert gw_mounts["/managed-config"]["read_only"]
    assert gw_mounts["/managed-health"]["source"] == "vpn-health"
    manager = gate["services"]["vpn-manager"]
    assert set(manager["networks"]) == {"manager-egress"}
    assert not manager.get("ports") and not manager.get("privileged")
    assert not manager.get("cap_add") and not manager.get("devices")
    assert manager["cap_drop"] == ["ALL"]
    assert manager["read_only"]
    assert manager["restart"] == "unless-stopped"
    mounts = {v["target"]: v for v in manager["volumes"]}
    assert set(mounts) == {"/seed/custom.ovpn", "/managed-config", "/managed-health", "/manager-state"}
    assert mounts["/seed/custom.ovpn"]["source"] == "/etc/teleview/vpngate/custom.ovpn"
    assert mounts["/seed/custom.ovpn"]["read_only"]
    assert mounts["/seed/custom.ovpn"].get("bind", {}).get("create_host_path", False) is False
    assert mounts["/managed-health"]["read_only"]
    assert mounts["/managed-config"]["source"] == "vpn-config"
    assert mounts["/manager-state"]["source"] == "vpn-state"
    assert all("docker.sock" not in str(v) for v in manager["volumes"] + gateway["volumes"])
    assert set(gate["volumes"]) == {"vpn-config", "vpn-health", "vpn-state"}
    sg = load("compose.vpn-gate.sg.yml")
    assert set(sg["services"]) == {"vpngate-sg", "vpn-manager-sg"}
    assert sg["networks"]["proxy"]["name"] == "teleview-proxy"
    sg_gateway = sg["services"]["vpngate-sg"]
    sg_manager = sg["services"]["vpn-manager-sg"]
    assert sg_gateway["networks"]["proxy"]["aliases"] == ["vpngate-sg"]
    assert not sg_gateway.get("ports") and sg_gateway["environment"]["FIREWALL"] == "on"
    assert sg_manager["environment"]["VPN_MANAGER_COUNTRY"] == "SG"
    assert sg_manager["environment"]["VPN_MANAGER_AUTO_BOOTSTRAP"] == "true"
    assert set(sg_manager["networks"]) == {"manager-egress"}
    assert set(sg["volumes"]) == {"vpn-sg-config", "vpn-sg-health", "vpn-sg-state"}
    sg_mounts = {v["target"]: v for v in sg_manager["volumes"]}
    assert set(sg_mounts) == {"/managed-config", "/managed-health", "/manager-state"}
    assert all(v["type"] == "volume" for v in sg_mounts.values())
    assert sg_mounts["/managed-config"]["source"] == "vpn-sg-config"
    assert sg_mounts["/managed-health"]["source"] == "vpn-sg-health"
    assert sg_mounts["/manager-state"]["source"] == "vpn-sg-state"
    manual = load("compose.vpn-gate.manual.yml")
    assert set(manual["services"]) == {"vpngate"}
    assert manual["services"]["vpngate"]["volumes"][0]["read_only"]
    print("Compose topology and resource parity OK")


if __name__ == "__main__":
    main()
