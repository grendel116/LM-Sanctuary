// Teach Spell
fn on_use(ctx) {
    ctx.teach_spell(ctx.param("spell_id", ""));
}
