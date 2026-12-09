"""Review-oriented rules over observed person/item actions.

These rules do not infer payment or a crime. They turn a documented sequence
into a candidate case when an item remains associated with someone at exit.
"""

from dataclasses import dataclass, field
from uuid import uuid4


@dataclass
class ItemEpisode:
    item_id: str
    label: str
    owner_visit_id: str
    picked_at: float
    actors: set[str] = field(default_factory=set)
    checkout_seconds: float = 0.0
    checkout_last_seen: float | None = None
    checkout_seen: bool = False
    possible_concealment: bool = False
    hand_in_bag: bool = False
    identity_uncertain: bool = False
    status: str = "held"
    facts: list[dict] = field(default_factory=list)


class VisitCaseEngine:
    """Maintains item episodes across people, cameras and checkout visits."""

    def __init__(self, minimum_checkout_seconds=15.0, max_checkout_sample_gap=2.0):
        self.minimum_checkout_seconds = float(minimum_checkout_seconds)
        self.max_checkout_sample_gap = float(max_checkout_sample_gap)
        self.items: dict[str, ItemEpisode] = {}
        # Tempo no Totem por visita, com ou sem item, para saber se a mão na
        # bolsa aconteceu depois de pagar (guardar as compras não é indício).
        self.visit_checkout: dict[str, list] = {}

    def observe(self, fact):
        """Apply one fact and return a review case only when an exit qualifies."""
        kind = fact["type"]
        visit_id = fact.get("visit_id")
        occurred_at = float(fact["occurred_at"])
        if kind == "pickup":
            item_id = fact.get("item_id") or f"I-{uuid4().hex[:12].upper()}"
            if item_id not in self.items:
                item = ItemEpisode(item_id, str(fact.get("label") or "item"), visit_id, occurred_at)
                item.actors.add(visit_id)
                item.identity_uncertain = fact.get("association_status") == "uncertain"
                self.items[item_id] = item
            self.items[item_id].facts.append({**fact, "item_id": item_id})
            return None

        if kind == "exit":
            return self._on_exit(visit_id, occurred_at, fact)

        if kind == "hand_in_bag":
            return self._on_hand_in_bag(visit_id, occurred_at, fact)

        if kind == "checkout_presence":
            seconds, last_seen = self.visit_checkout.get(visit_id, (0.0, None))
            if last_seen is not None and 0 < occurred_at - last_seen <= self.max_checkout_sample_gap:
                seconds += occurred_at - last_seen
            self.visit_checkout[visit_id] = [seconds, occurred_at]
            for item in self.items.values():
                if item.owner_visit_id != visit_id or item.status != "held":
                    continue
                if not item.checkout_seen:
                    item.facts.append({**fact, "type": "checkout_observed", "item_id": item.item_id})
                if item.checkout_last_seen is not None:
                    gap = occurred_at - item.checkout_last_seen
                    if 0 < gap <= self.max_checkout_sample_gap:
                        item.checkout_seconds += gap
                item.checkout_last_seen = occurred_at
                item.checkout_seen = True
                item.identity_uncertain |= fact.get("association_status") == "uncertain"
            return None

        if kind == "checkout_leave":
            if visit_id in self.visit_checkout:
                self.visit_checkout[visit_id][1] = None
            for item in self.items.values():
                if item.owner_visit_id == visit_id and item.status == "held":
                    item.checkout_last_seen = None
            return None

        item = self.items.get(fact.get("item_id"))
        if item is None or item.status != "held":
            return None
        item.identity_uncertain |= fact.get("association_status") == "uncertain"
        if kind == "transfer":
            new_owner = fact.get("to_visit_id")
            if new_owner and new_owner != item.owner_visit_id:
                item.actors.add(new_owner)
                item.owner_visit_id = new_owner
                item.checkout_seconds = 0.0
                item.checkout_last_seen = None
                item.checkout_seen = False
        elif kind == "return":
            item.status = "returned"
        elif kind == "left_behind":
            item.status = "left_behind"
        elif kind == "possible_concealment":
            item.possible_concealment = True
        else:
            return None
        item.facts.append(fact)
        return None

    def _on_hand_in_bag(self, visit_id, occurred_at, fact):
        """Open (or extend) an episode for an unidentified item put in a bag.

        The generic detector cannot see most products, so the gesture stands in
        for the item. A gesture after enough time at the Totem is someone
        packing what they paid for and is ignored.
        """
        if self.visit_checkout.get(visit_id, (0.0, None))[0] >= self.minimum_checkout_seconds:
            return None
        episode = next((item for item in self.items.values()
                        if item.hand_in_bag and item.owner_visit_id == visit_id and item.status == "held"), None)
        if episode is None:
            episode = ItemEpisode(f"I-{uuid4().hex[:12].upper()}", "item não identificado", visit_id, occurred_at)
            episode.actors.add(visit_id)
            episode.hand_in_bag = True
            self.items[episode.item_id] = episode
        episode.identity_uncertain |= fact.get("association_status") == "uncertain"
        episode.facts.append({**fact, "item_id": episode.item_id})
        return None

    def _on_exit(self, visit_id, occurred_at, fact):
        self.visit_checkout.pop(visit_id, None)
        held = [
            item for item in self.items.values()
            if item.owner_visit_id == visit_id and item.status == "held"
        ]
        if not held:
            return None

        suspicious = []
        for item in held:
            reasons = []
            if not item.checkout_seen:
                reasons.append("totem_nao_observado")
            elif item.checkout_seconds < self.minimum_checkout_seconds:
                reasons.append("tempo_no_totem_curto")
            if item.possible_concealment:
                reasons.append("possivel_ocultacao")
            if item.hand_in_bag:
                # Alone it is Atenção; with no Totem passage the reason above
                # (totem_nao_observado) makes the case Revisar.
                reasons.append("mao_na_bolsa")
            if item.identity_uncertain or fact.get("association_status") == "uncertain":
                reasons.append("associacao_incerta")
            item.status = "exited"
            item.facts.append(fact)
            if reasons:
                suspicious.append((item, reasons))
        if not suspicious:
            return None

        actors = set()
        all_facts = []
        items = []
        for item, reasons in suspicious:
            actors.update(item.actors)
            all_facts.extend(item.facts)
            items.append({
                "item_id": item.item_id,
                "label": item.label,
                "owner_at_exit": item.owner_visit_id,
                "actors": sorted(item.actors),
                "checkout_seconds_observed": round(item.checkout_seconds, 2),
                "reasons": reasons,
            })
        all_facts.sort(key=lambda entry: float(entry["occurred_at"]))
        review_reasons = {"totem_nao_observado", "possivel_ocultacao"}
        # An uncertain person-item association caps the item at Atenção: the
        # usual cause is a group where one person pays for everyone, and a
        # Revisar alert could point the owner at the wrong person.
        severity = "review" if any(review_reasons.intersection(reasons)
                                   and "associacao_incerta" not in reasons
                                   for _item, reasons in suspicious) else "attention"
        return {
            "case_id": f"C-{uuid4().hex[:12].upper()}",
            "status": "possible_incident",
            "review_required": True,
            "severity": severity,
            "description": "Possível ocorrência para revisão; as imagens não comprovam pagamento ou furto.",
            "visit_id": visit_id,
            "participants": sorted(actors),
            "started_at": min(item.picked_at for item, _ in suspicious),
            "ended_at": occurred_at,
            "items": items,
            "facts": all_facts,
            "hand_in_bag": any(item.hand_in_bag for item, _ in suspicious),
            "identity_uncertain": any(item.identity_uncertain for item, _ in suspicious) or any(
                entry.get("association_status") == "uncertain" for entry in all_facts
            ),
        }
