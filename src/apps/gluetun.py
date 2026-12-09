from pydantic import BaseModel, Field
from src.apps.base_app import BaseApp

class GluetunConfig(BaseModel):
    VPN_SERVICE_PROVIDER: str = Field(default="mullvad", description="VPN Provider (e.g. mullvad, custom, protonvpn)")
    VPN_TYPE: str = Field(default="wireguard", description="VPN Type (wireguard or openvpn)")
    WIREGUARD_PRIVATE_KEY: str = Field(default="", description="Wireguard Private Key", json_schema_extra={"is_secret": True})
    WIREGUARD_ADDRESSES: str = Field(default="", description="Wireguard Addresses")
    OPENVPN_USER: str = Field(default="", description="OpenVPN Username")
    OPENVPN_PASSWORD: str = Field(default="", description="OpenVPN Password", json_schema_extra={"is_secret": True})
    SERVER_COUNTRIES: str = Field(default="", description="Server Countries (e.g. Switzerland)")
    ADDITIONAL_PORTS: str = Field(default="", description="Extra ports to expose (e.g. 5030:5030)")
    ROUTED_SERVICES: str = Field(default="", description="Services to route through this VPN")

class GluetunApp(BaseApp):
    key = "gluetun"
    name = "Gluetun VPN"
    port = 8000
    category = "vpn"
    description = "Centralized VPN client container. Route other containers through Gluetun to easily encrypt their traffic."
    stack_group = "maintenance"
    recommendations = []
    is_configurable = True
    has_widget = False
    config_model = GluetunConfig

    def get_compose_template(self) -> str:
        return """  gluetun:
    image: qmcgaw/gluetun:v3
    container_name: gluetun
    cap_add:
      - NET_ADMIN
    devices:
      - /dev/net/tun:/dev/net/tun
    <<: *common-keys-apps
    environment:
      - VPN_SERVICE_PROVIDER=$VPN_SERVICE_PROVIDER
      - VPN_TYPE=$VPN_TYPE
      - WIREGUARD_PRIVATE_KEY=$WIREGUARD_PRIVATE_KEY
      - WIREGUARD_ADDRESSES=$WIREGUARD_ADDRESSES
      - OPENVPN_USER=$OPENVPN_USER
      - OPENVPN_PASSWORD=$OPENVPN_PASSWORD
      - SERVER_COUNTRIES=$SERVER_COUNTRIES
      - TZ=$TZ
    volumes:
      - $DOCKERDIR/appdata/gluetun:/gluetun
    ports:
      - ${GLUETUN_PORT:-8000}:8000
"""
