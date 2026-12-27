//! Exported files never overwrite others and never leave their folder.

use medora_core::files::save_new;

#[test]
fn a_second_export_gets_its_own_name() {
    let folder = tempfile::tempdir().expect("a folder");
    let names: Vec<String> = ["one", "two", "three"]
        .iter()
        .map(|text| save_new(folder.path(), "h1-2026.csv", text).expect("saved"))
        .map(|path| path.file_name().expect("a name").to_string_lossy().into_owned())
        .collect();
    assert_eq!(names, ["h1-2026.csv", "h1-2026 (2).csv", "h1-2026 (3).csv"]);
    assert_eq!(std::fs::read_to_string(folder.path().join("h1-2026.csv")).expect("readable"), "one");
}

#[test]
fn a_name_cannot_be_a_way_out() {
    let folder = tempfile::tempdir().expect("a folder");
    for name in ["../x.csv", "a/b.csv", "a\\b.csv", "C:x.csv", "x.exe", ".csv", "..csv", "", "a\0.csv"] {
        assert_eq!(save_new(folder.path(), name, "x").expect_err(name).code, "file_name");
    }
}
