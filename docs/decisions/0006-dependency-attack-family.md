# 0006: Add the dependency_attack family (2026-09-27)

- Context: The breadth pass found slopsquatting (registering package names that models hallucinate) and could not slot it: no attack family covered attacks through package registries, although `supply_chain` is a component column. `product_security` covers the delivered product's own flaws and `tool_poisoning` covers agent tool metadata. The saturation log flagged the gap as designed.
- Decision: Add `dependency_attack` ("Dependency & registry attacks") to `matrix/axes.json` `attack_families`. It covers slopsquatting, typosquatting, dependency confusion, mutable tags re-pointed at malicious code, and agent-chosen vulnerable versions. Existing entries S123, S126, and S151 gain it as an additional mapping.
- Rejected: mapping slopsquatting onto `product_security` and `tool_poisoning` (keeps the frame smaller but hides a distinct attack surface behind families about other things).
- Consequences: 15 attack families. `vad-attacker` now draws dependency attacks from their own family when attacking the dependency gate.
- Status: accepted
