// Restore Resource Pool
fn on_use(ctx) {
    ctx.restore_pool(ctx.param("pool", "health"), ctx.param("magnitude", 35.0));
}
