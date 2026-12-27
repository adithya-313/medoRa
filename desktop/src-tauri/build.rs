//! Runs before the program is built: Tauri checks its settings and puts the icon into the .exe file.

fn main() {
    tauri_build::build();
}
