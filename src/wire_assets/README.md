# Wire Probe Frozen Assets

Coloque aqui a captura real do cliente OpenCode para a sonda de quota
(`kore_wire.build_probe_payload` / `opennexus_gateway.probe_quota`):

| Arquivo | Conteúdo obrigatório |
|---|---|
| `assets_tools.json` | Array JSON com as 299 tools reais do cliente (dummies são rejeitados com 429) |
| `assets_head.txt` | Primeira linha real do system prompt do cliente |
| `assets_env.txt` | Bloco `<env>...</env>` real do system prompt do cliente |

Enquanto `assets_tools.json` tiver menos de 298 tools reais ou `assets_head.txt` /
`assets_env.txt` estiverem vazios, `kore_wire.assets_status()["complete"]` retorna
`False` e `probe_quota()` reporta `inconclusive` com `reason="wire_assets_incomplete"`
em vez de gerar falsos 429 sintéticos.
