// Pick Up
fn on_init(ctx) {
    ctx.add_activator(#{
        id: ctx.param("id", "pickup"),
        kind: "pickup",
        prompt: ctx.param("prompt", "Pick Up"),
        offset: ctx.param("offset", [0.0, 0.0, 0.0]),
        sound_effects: #{ pickup: ctx.param("pickup_sfx", "") },
    });
}

fn on_interact(ctx) {
    ctx.set("action_pickup", #{ prompt: ctx.param("prompt", "Pick Up") });
    let sfx = ctx.param("pickup_sfx", "");
    if sfx != "" {
        ctx.play_sfx(sfx);
    }
}
