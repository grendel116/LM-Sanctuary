pub mod actor_sculpt;
pub mod config;
pub mod elements;
pub mod form_id;
pub mod glb_mesh;
pub mod mesh_gen;
pub mod opak;
pub mod particles;
pub mod reactions;
pub mod records;
pub mod save;
pub mod scripts;
pub mod skeleton;
pub mod texture_gen;
pub mod vfs;
pub mod xpbd;

#[cfg(test)]
mod engine_tests {
    use super::*;

    #[test]
    fn form_ids_and_vfs_traversal_protection_work() {
        let fid = form_id::FormId::new_full(0x01, 0x000123).expect("encode form id");
        assert_eq!((fid.0 >> 24) as u8, 0x01);
        let root = std::env::temp_dir().join(format!("oasis_vfs_cap_{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        let plug = root.join("synth.oesm");
        std::fs::create_dir_all(&plug).unwrap();
        let vfs = vfs::OasisVfs::from_plugin_dirs(root.clone(), &[("synth".into(), plug)]).unwrap();
        assert!(vfs.resolve("../secret.txt").is_err());
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn procedural_glb_and_particle_simulation_work() {
        let glb = mesh_gen::gen_floor_tile_2m_glb().to_glb_bytes();
        assert!(glb.starts_with(b"glTF"));
        let _sim = particles::ParticleSimulation::new(Vec::new()).expect("particle sim");
    }

    #[test]
    fn save_delta_and_interface_configs_validate_roundtrip() {
        let root = std::env::temp_dir().join(format!("oasis_save_cfg_{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        let save_path = root.join("saves/slot1.osav");
        let delta = save::SaveDelta {
            schema_version: save::SAVE_SCHEMA_VERSION,
            cell_id: "synth:cell_a".to_string(),
            tick: 180,
            seed: 99,
            player_ref_id: "actor_01".to_string(),
            player_hp: 82.5,
            player_sp: 70.0,
            player_mp: 64.0,
            entity_transforms: Default::default(),
            spawned_entities: Vec::new(),
            despawned_refs: vec!["prop_01".to_string()],
            light_states: Default::default(),
            world_flags: vec!["gate_open".to_string()],
            quest_stages: [("synth:q1".to_string(), 20)].into_iter().collect(),
            inventories: Default::default(),
            completed_scenes: Vec::new(),
            visited_topics: Vec::new(),
            equipped_apparel: Default::default(),
        };
        delta.save_to_path(&save_path).expect("save delta");
        let loaded = save::SaveDelta::load_from_path(&save_path).expect("load delta");
        assert_eq!(loaded, delta);

        let mixer = config::AudioMixerConfig::from_yaml_str(
            "schema_version: 1\nmaster: 0.9\nsfx: 1.0\nambient: 0.5\ndialogue: 1.0\nui: 0.8\n",
        )
        .expect("valid audio mixer");
        assert!((mixer.master - 0.9).abs() < 1e-6);
        assert!(config::AudioMixerConfig::from_yaml_str("schema_version: 1\nmaster: 5.0\n").is_err());

        let phys = config::PhysicsConfig::from_yaml_str(
            "schema_version: 1\ntick_hz: 60\ngravity_mps2: -9.81\nsolver_iterations: 8\n",
        )
        .expect("valid physics config");
        assert_eq!(phys.solver_iterations, 8);
        assert!(config::PhysicsConfig::from_yaml_str("schema_version: 1\ntick_hz: 5\n").is_err());

        let _ = std::fs::remove_dir_all(&root);
    }
}
