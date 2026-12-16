pub mod actor_sculpt;
pub mod elements;
pub mod form_id;
pub mod glb_mesh;
pub mod mesh_gen;
pub mod opak;
pub mod particles;
pub mod reactions;
pub mod records;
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
}
