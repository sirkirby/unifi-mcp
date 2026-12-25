"""What each UniFi application is to a person, and what bots can do in it at each level."""

from __future__ import annotations

# What it is, and whether to suggest including it.
APPLICATIONS = {
    "network": ("devices, Wi-Fi, clients", True),
    "protect": ("cameras and sensors", True),
    "access": ("doors and who uses them", True),
    "drive": ("files on a UniFi NAS", False),
    "innerspace": ("floor plans of your home", False),
}
# Examples of what the servers' tools do at each level above looking. Every change in Access can decide
# who gets in, so it has no middle choice.
CHANGES = {
    "network": "rename devices, blink their lights, run speed tests, make backups",
    "protect": "turn lights on, ring chimes, change what a screen shows, arm the alarm",
    "drive": "create a shared drive",
    "innerspace": "draw walls, rename floor plans",
}
DISRUPTS = {
    "network": "change firewall rules, Wi-Fi and DNS, limit speeds, block devices, restart equipment, delete things",
    "protect": "move cameras, change their settings and alarm rules, disarm the alarm, stop recording, delete things",
    "access": "add or remove PINs and cards, make visitor passes, change doors and who may use them",
    "drive": "change which computers can reach your files",
    "innerspace": "remove walls, change a plan's scale",
}


def levels(name: str) -> list[str]:
    """What a person can choose for an app, least first."""
    return ["look", *(["change"] if name in CHANGES else []), "disrupt"]
