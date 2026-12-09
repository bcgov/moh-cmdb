"""Import profiles: how a CSV maps onto a CMDBuild class. Edit/add profiles to match real exports.

A profile has:
  class_name      target CMDBuild class
  key_columns     CSV column(s) that identify a row; joined with ':' and matched against Code
  columns         csv column -> (CMDB attribute, converter)
  parent          optional one-to-many link: {"column", "class", "attribute"}; the CSV column holds the
                  parent's Code, which is resolved to the parent card id and stored in `attribute`
  description_col optional CSV column used for Description (falls back to the key)
"""
import ipaddress
import re
from dataclasses import dataclass, field
from datetime import date


def _text(v):
    return v.strip()


def _int(v):
    return int(float(v))


def _ip(v):
    return str(ipaddress.ip_address(v.strip()))


def _bool(v):
    s = v.strip().lower()
    if s in ("true", "yes", "y", "1"):
        return True
    if s in ("false", "no", "n", "0"):
        return False
    raise ValueError("not a boolean")


def _date(v):
    return date.fromisoformat(v.strip()).isoformat()


def _mac(v):
    s = re.sub(r"[^0-9a-fA-F]", "", v)
    if len(s) != 12:
        raise ValueError("bad MAC")
    return ":".join(s[i:i + 2] for i in range(0, 12, 2)).lower()


@dataclass
class Profile:
    name: str
    class_name: str
    key_columns: list
    columns: dict
    key_attribute: str = "Code"
    parent: dict = None
    description_col: str = None
    required: list = field(default_factory=list)
    # reference attributes: csv column -> Ref (the cell holds a human value that is resolved to a card id)
    refs: dict = field(default_factory=dict)
    # lookup attributes: csv column -> (attribute, lookup type); matched on lookup code or description
    lookups: dict = field(default_factory=dict)
    # class hierarchy: csv column choosing the concrete class when a new card is created
    type_column: str = None
    type_map: dict = field(default_factory=dict)
    # values applied only when a card is created: attribute -> (lookup type, code)
    create_defaults: dict = field(default_factory=dict)
    # classes whose cards are loaded for matching (default: class_name). Needed for hierarchies because
    # listing a parent class omits subclass-specific columns, which would cause false "changes".
    load_classes: tuple = ()


@dataclass
class Ref:
    attr: str
    target: str                 # class the value is looked up in
    match: tuple = ("Code",)    # attributes tried in order, case-insensitive
    create: bool = False        # create the target card (Code=value) when missing
    only_types: tuple = ()      # restrict to these server types (csv type value), e.g. ("virtual",)


PROFILES = {
    # Original demo class that ships with CMDBuild
    "server": Profile(
        "server", "Server", ["hostname"],
        {"hostname": ("Code", _text), "ip_address": ("IPAddress", _ip), "os": ("OperatingSystem", _text),
         "environment": ("Environment", _text), "cpu_count": ("CPUNumber", _int), "ram_gb": ("RAM", _int),
         "disk_gb": ("HDSize", _int), "serial_number": ("SerialNumber", _text), "model": ("Model", _text)}),

    # Richer test class created for the pilot
    "infra_server": Profile(
        "infra_server", "InfraServer", ["hostname"],
        {"hostname": ("Code", _text), "fqdn": ("FQDN", _text), "ip_address": ("IPAddress", _ip),
         "os": ("OperatingSystem", _text), "os_version": ("OSVersion", _text),
         "environment": ("Environment", _text), "datacenter": ("Datacenter", _text),
         "owner": ("Owner", _text), "business_unit": ("BusinessUnit", _text),
         "status": ("ServerStatus", _text), "vendor": ("Vendor", _text), "model": ("Model", _text),
         "serial_number": ("SerialNumber", _text), "cpu_count": ("CPUCount", _int),
         "ram_gb": ("RAMGB", _int), "disk_gb": ("DiskGB", _int), "is_virtual": ("IsVirtual", _bool),
         "last_patched": ("LastPatched", _date), "description": ("Description", _text)}),

    # Child rows: many interfaces per server
    "server_nic": Profile(
        "server_nic", "ServerNic", ["hostname", "nic_name"],
        {"mac_address": ("MACAddress", _mac), "ip_address": ("IPAddress", _ip), "vlan": ("VLAN", _int),
         "speed_mbps": ("SpeedMbps", _int), "is_primary": ("IsPrimary", _bool)},
        parent={"column": "hostname", "class": "InfraServer", "attribute": "Server"},
        description_col="nic_name"),
}

SERVER_TYPES = {"physical": "PhysicalServer", "virtual": "VirtualServer", "cloud": "Cloud"}

# Production-shaped profile: the whole Server hierarchy (PhysicalServer / VirtualServer / Cloud).
# Only the columns below are ever written by the import; every other attribute (owner, support teams,
# status, backup settings, RFC ...) stays under manual control in the CMDB.
PROFILES["cmdb_server"] = Profile(
    "cmdb_server", "Server", ["hostname"],
    {"hostname": ("Code", _text), "cpu_count": ("CPUQuantity", _int), "cpu_type": ("CPU_Type", _text),
     "ram_gb": ("RAM", _int), "serial_number": ("ServerSerialNumber", _text),
     "install_date": ("ServerInstallDate", _date)},
    refs={"os": Ref("OS", "OS", ("Description",)),
          "vlan": Ref("VLAN", "VLAN", ("Description", "Code")),
          "fqdn": Ref("FQDName", "DNS", ("Code",), create=True)},
    type_column="server_type", type_map=SERVER_TYPES, load_classes=tuple(SERVER_TYPES.values()),
    create_defaults={"ServerStatus": ("ServerStatus", "Operational")})


def row_to_attributes(profile, row):
    """Convert a CSV row to (key, attrs). Raises ValueError on bad data.

    Blank cells are ignored: an empty value never overwrites existing CMDB data.
    """
    parts = []
    for col in profile.key_columns:
        v = (row.get(col) or "").strip()
        if not v:
            raise ValueError(f"missing required column '{col}'")
        parts.append(v)
    key = ":".join(parts)
    attrs = {}
    for col, (attr, conv) in profile.columns.items():
        raw = row.get(col)
        if raw is None or not raw.strip():
            continue
        try:
            attrs[attr] = conv(raw)
        except (ValueError, TypeError):
            raise ValueError(f"column '{col}': invalid value {raw!r}") from None
    attrs[profile.key_attribute] = key
    if "Description" not in attrs:
        attrs["Description"] = (row.get(profile.description_col) or "").strip() if profile.description_col else key
        attrs["Description"] = attrs["Description"] or key
    return key, attrs
