// Wear Garment
fn on_init(ctx) {
    ctx.add_activator(#{
        id: ctx.param("id", "wear"),
        kind: "interact",
        prompt: ctx.param("prompt", "Wear"),
        offset: ctx.param("offset", [0.0, 0.0, 0.0]),
    });
}

fn on_interact(ctx) {
    ctx.set("action_wear", #{ prompt: ctx.param("prompt", "Wear") });
}
