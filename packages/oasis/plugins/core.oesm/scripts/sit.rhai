// Sit Marker
fn on_init(ctx) {
    ctx.add_activator(#{
        id: ctx.param("id", "seat"),
        kind: "sit",
        prompt: ctx.param("prompt", "Sit"),
        posture: ctx.param("posture", "sitting"),
        offset: ctx.param("offset", [0.0, 0.0, 0.0]),
        facing_yaw_deg: ctx.param("facing_yaw_deg", 0.0),
    });
}

fn on_interact(ctx) {
    ctx.set("action_sit", #{
        prompt: ctx.param("prompt", "Sit"),
        posture: ctx.param("posture", "sitting"),
        offset: ctx.param("offset", [0.0, 0.0, 0.0]),
    });
}
