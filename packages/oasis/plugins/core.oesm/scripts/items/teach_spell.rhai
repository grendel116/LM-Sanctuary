/*---
id: core:script_teach_spell
display_name: Teach Spell
attaches_to: [Item]
events: [on_use]
writes: [teach_spell]
params:
  - key: spell_id
    type: string
    doc: Spell script ID taught by this tome
    required: true
---*/

fn on_use(ctx) {
    ctx.set("teach_spell", ctx.param("spell_id"));
}
