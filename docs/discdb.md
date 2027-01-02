# TheDiscDB

Lookups are advisory and fail open. Join titles on `.mpls`, never MakeMKV index.

```
ripknife discdb lookup              # hash the tray disc
ripknife discdb lookup --hash ABC
ripknife discdb library             # local Shows vs DiscDB titles
ripknife discdb contribute <disc-id>
```

A miss writes `staging/discdb-pending/<id>.json` and prints https://thediscdb.com/contribute (Chrome/Edge, GitHub login, structure only). Nothing is uploaded automatically.

Map logs `discdb hit` / `discdb miss` and still falls through to the LLM when DiscDB has no row (Fringe).
