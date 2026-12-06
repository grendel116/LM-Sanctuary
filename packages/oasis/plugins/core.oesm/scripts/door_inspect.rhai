// Door Interact
fn on_init(ctx) {
    ctx.add_activator(#{
        id: ctx.param("id", "door"),
        kind: "interact",
        prompt: ctx.param("prompt", "Inspect Door"),
        offset: ctx.param("offset", [0.0, 0.0, 0.0]),
        sound_effects: #{
            open: ctx.param("open_sfx", "core:sfx_door_open"),
            close: ctx.param("close_sfx", "core:sfx_door_close"),
        },
    });
}

fn on_interact(ctx) {
    ctx.set("action_door", #{
        prompt: ctx.param("prompt", "Inspect Door"),
        open_sfx: ctx.param("open_sfx", "core:sfx_door_open"),
        close_sfx: ctx.param("close_sfx", "core:sfx_door_close"),
    });
}
