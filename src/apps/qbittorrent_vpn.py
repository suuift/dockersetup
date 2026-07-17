from pydantic import BaseModel, Field
from src.apps.base_app import BaseApp

class QbittorrentVpnConfig(BaseModel):
    VPN_PROV: str = Field(default="custom", description="VPN Provider (e.g. custom, mullvad, pia)")
    VPN_CLIENT: str = Field(default="wireguard", description="VPN Client (e.g. wireguard, openvpn)")
    VPN_USER: str = Field(default="", description="VPN Username")
    VPN_PASS: str = Field(default="", description="VPN Password", json_schema_extra={"is_secret": True})
    LAN_NETWORK: str = Field(default="192.168.1.0/24", description="Local Network Range (e.g. 192.168.1.0/24)")

class QbittorrentVpnApp(BaseApp):
    key = "qbittorrent-vpn"
    name = "qBittorrent-VPN"
    port = 8081
    category = "torrents-vpn"
    description = "Advanced BitTorrent client bundled with a VPN client and an automatic killswitch to ensure all traffic is encrypted and anonymous."
    stack_group = "downloaders"
    recommendations = []
    is_configurable = False
    has_widget = True
    config_model = QbittorrentVpnConfig

    def get_compose_template(self) -> str:
        return """  qbittorrent-vpn:
    image: binhex/arch-qbittorrentvpn:latest
    container_name: qbit-vpn
    <<: *common-keys-apps
    environment:
      - VPN_ENABLED=yes
      - VPN_PROV=$VPN_PROV
      - VPN_CLIENT=$VPN_CLIENT
      - VPN_USER=$VPN_USER
      - VPN_PASS=$VPN_PASS
      - LAN_NETWORK=$LAN_NETWORK
      - NAME_SERVERS=1.1.1.1,8.8.8.8
      - STRICT_PORT_FORWARD=yes
      - ENABLE_PRIVOXY=yes
      - WEBUI_PORT=8081
      - PUID=$PUID
      - PGID=$PGID
      - TZ=$TZ
    volumes:
      - $DOCKERDIR/appdata/qbit-vpn/config:/config
      - $DATADRIVE/downloads:/data
    ports:
      - ${QBITTORRENT_VPN_PORT:-8081}:8081
      - 8118:8118
      - 6881:6881
      - 6881:6881/udp
    cap_add:
      - NET_ADMIN
"""

    def run_stitching(self, keys: dict, deploy_dir: str, rest_invoker) -> list:
        from src.apps.stitch_helpers import stitch_qbittorrent
        results = []
        stitch_qbittorrent(self, keys, rest_invoker, results, qbit_host="qbit-vpn", client_name=self.name)
        return results
