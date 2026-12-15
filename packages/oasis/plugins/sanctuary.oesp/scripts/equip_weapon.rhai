// Equip Weapon or Shield
fn on_init(ctx) {
    ctx.add_activator(#{
        id: ctx.param("id", "grip"),
        kind: "pickup",
        prompt: ctx.param("prompt", "Equip"),
        equip_slot: ctx.param("equip_slot", "right_hand"),
        weapon_class: ctx.param("weapon_class", "short"),
        grip_euler_deg: ctx.param("grip_euler_deg", [90.0, 0.0, 0.0]),
        attach_offset: ctx.param("attach_offset", [0.0, 0.0, 0.0]),
        offset: ctx.param("offset", [0.0, 0.0, 0.0]),
        sound_effects: #{ loose: ctx.param("loose_sfx", "") },
    });
}

fn on_interact(ctx) {
    ctx.set("action_equip", #{
        prompt: ctx.param("prompt", "Equip"),
        equip_slot: ctx.param("equip_slot", "right_hand"),
        weapon_class: ctx.param("weapon_class", "short"),
    });
}
