# TheDiscDB

Lookups are advisory and fail open. Join titles on `.mpls`, never MakeMKV index.

Public maps: [DataKnifeAI/cuehash](https://github.com/DataKnifeAI/cuehash).

```
ripknife discdb pull                # clone/ff Cuehash
ripknife discdb lookup              # hash the tray disc
ripknife discdb lookup --hash ABC
ripknife discdb library             # local Shows vs DiscDB titles
ripknife discdb contribute <disc-id>
```

`RIPKNIFE_DISC_DB` or a sibling `cuehash/discs` next to `ripknife-configs`.

A miss writes `staging/discdb-pending/<id>.json` and prints https://thediscdb.com/contribute (Chrome/Edge, GitHub login, structure only). Nothing is uploaded automatically.

Map logs `discdb hit` / `discdb miss` and still falls through to the LLM when DiscDB has no row (Fringe).
