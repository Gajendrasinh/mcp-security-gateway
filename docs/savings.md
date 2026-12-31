# Savings estimate

These figures are a calculation, not measured customer data. Replace the assumptions with your own.

| Input | Value |
| --- | --- |
| MCP servers | 5 |
| Adding access control, approvals and logging to one server | 16 h |
| Gateway setup, once | 8 h |
| Rules and tool review for each server | 1 h |
| Evidence for reviews, each month | 4 h before, 0.5 h after |
| Gateway maintenance, each month | 1 h |
| Hourly rate | $75 |

```
without = 5 x 16 + 12 x 4                      = 128 h
with    = (8 + 5 x 1) + 12 x 0.5 + 12 x 1      = 31 h
saved   = 128 - 31                             = 97 h
value   = 97 x $75                             = $7,275
```

With one server and no review work, the gateway costs more time than it saves in the first year
(21 h against 16 h). Security is then the reason to use it, not effort.
