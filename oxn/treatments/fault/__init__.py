"""Fault treatments: network faults and killed pods, to see how the SUE copes with them"""

from oxn.treatments.fault.kill import KillTreatment
from oxn.treatments.fault.network_delay import NetworkDelayTreatment
from oxn.treatments.fault.packet_corruption import PacketCorruptionTreatment
from oxn.treatments.fault.packet_loss import PacketLossTreatment
from oxn.treatments.fault.planned import PacketReorderTreatment, SlotTreatment

__all__ = [
    "NetworkDelayTreatment",
    "PacketLossTreatment",
    "PacketCorruptionTreatment",
    "KillTreatment",
    "PacketReorderTreatment",
    "SlotTreatment",
]
