// Warm Hands at Flame
fn on_init(ctx) {
    ctx.add_activator(#{
        id: ctx.param("id", "warm_hands"),
        kind: "interact",
        prompt: ctx.param("prompt", "Warm Hands at Flame"),
        offset: ctx.param("offset", [0.0, 0.40, 0.0]),
    });
}

fn on_interact(ctx) {
    ctx.warm_hands();
}
