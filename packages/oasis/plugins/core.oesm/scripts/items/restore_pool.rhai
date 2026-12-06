/*---
id: core:script_restore_pool
display_name: Restore Resource Pool
attaches_to: [Item]
events: [on_use]
writes: [restore_pool]
params:
  - key: pool
    type: enum
    doc: Target actor pool to restore
    enum_values: [health, magicka, stamina]
    default: "health"
  - key: magnitude
    type: number
    doc: Amount restored
    default: 35.0
---*/

fn on_use(ctx) {
    ctx.set("restore_pool", #{
        pool: ctx.param("pool"),
        magnitude: ctx.param("magnitude"),
    });
}
