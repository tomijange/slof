# 56. Params of carbon_autoscale

**Compared to GOXN:** the params of `carbon_autoscale` are in a module of their own. GOXN had no carbon-aware treatment.

## Summary

`carbon_autoscale.py` held the params models of the treatment and the treatment itself, 529 lines. The params, with their checks of targets, modes and bands, were the larger part.

| | GOXN | After this change |
|---|---|---|
| `carbon_autoscale.py` | None | 326 lines, the treatment |
| `carbon_autoscale_params.py` | None | 218 lines: `ScalingSettings`, `ScalingTarget`, `HpaSettings`, `Mode` and `CarbonAutoscaleParams` |

## The params module

**Now documented in:** [Architecture: Packages](../architecture.md#packages)

`oxn` checks the params while it parses the spec, for `params` and for every band, and the treatment applies them. The two do not depend on each other beyond `CarbonAutoscaleParams`, which `carbon_autoscale.py` imports. `schema.json` is unchanged.

**What this breaks.** Import `ScalingSettings`, `ScalingTarget`, `HpaSettings` and `Mode` from `carbon_autoscale_params`. `CarbonAutoscaleParams` can still be imported from `carbon_autoscale` as well.

## Known limitations

- Every other treatment keeps its params in its treatment module. They are small, so a second module would not help.
