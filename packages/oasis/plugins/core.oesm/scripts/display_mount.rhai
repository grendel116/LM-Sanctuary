// Display Mount
fn on_init(ctx) {
    ctx.add_activator(#{
        id: ctx.param("id", "display_slot"),
        kind: "display_mount",
        prompt: ctx.param("prompt", "Hang Equipped Weapon"),
        offset: ctx.param("offset", [0.0, 0.0, 0.0]),
    });
}

fn on_interact(ctx) {
    ctx.set("action_display_mount", #{ prompt: ctx.param("prompt", "Hang Equipped Weapon") });
}
