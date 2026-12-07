def _fstab_options(host, mountpoint):
    """Return the fstab options field for a mount point, or None."""
    for line in host.file("/etc/fstab").content_string.splitlines():
        fields = line.split()
        if len(fields) >= 4 and fields[1] == mountpoint:
            return fields[3].split(",")
    return None


def test_volume_group_and_logical_volumes(host):
    result = host.run("lvs --noheadings --options lv_name molecule_vg")
    assert result.rc == 0
    assert set(result.stdout.split()) == {
        "plain",
        "plainboot",
        "encrypted-crypto",
    }


def test_filesystems_are_mounted(host):
    for path in ("/srv/plainboot", "/srv/encrypted"):
        result = host.run("findmnt --noheadings --output FSTYPE --mountpoint %s", path)
        assert result.rc == 0
        assert result.stdout.strip() == "ext4"


def test_present_volume_is_recorded_but_not_mounted(host):
    assert _fstab_options(host, "/srv/plain") is not None
    result = host.run(
        "findmnt --noheadings --output FSTYPE --mountpoint %s", "/srv/plain"
    )
    assert result.rc != 0


def test_encrypted_volume_is_open_without_staged_key(host):
    assert host.run("test -b /dev/mapper/encrypted").rc == 0
    assert host.run("cryptsetup status encrypted").rc == 0
    assert not host.file("/var/cache/ansible-lvm/molecule").exists


def _managed_mountpoints(host):
    """Mount points this role put in fstab, read back from fstab."""
    found = []
    for line in host.file("/etc/fstab").content_string.splitlines():
        fields = line.split()
        if len(fields) >= 4 and fields[1].startswith("/srv/"):
            found.append(fields[1])
    return sorted(found)


def _mount_unit(host, mountpoint):
    escaped = host.run("systemd-escape --path --suffix=mount %s", mountpoint)
    assert escaped.rc == 0, escaped.stderr
    return escaped.stdout.strip()


def _unit_property(host, unit, prop):
    shown = host.run("systemctl show --property=%s --value %s", prop, unit)
    assert shown.rc == 0, shown.stderr
    return shown.stdout.strip()


def test_every_managed_fstab_entry_has_a_generated_mount_unit(host):
    """An fstab line systemd never parsed is a mount that never happens.

    Nothing else here distinguishes the two: `systemctl show` exits 0 and
    prints an empty value for a unit that does not exist, so any assertion
    phrased as "property X is absent" is satisfied by a missing unit too.

    ⛔ Do NOT extend this to local-fs.target ordering. Under container
    systemd the fstab generator emits the .mount units but creates no
    local-fs.target.requires/ directory at all, so neither the inclusion
    nor the exclusion of local-fs.target is observable here -- an
    assertion either way is green regardless of what the role did.
    """
    mountpoints = _managed_mountpoints(host)
    assert mountpoints, "no role-managed fstab entries to check"

    for mountpoint in mountpoints:
        unit = _mount_unit(host, mountpoint)
        assert _unit_property(host, unit, "LoadState") == "loaded", unit
        assert _unit_property(host, unit, "UnitFileState") == "generated", (
            f"{unit} is not generated from fstab, so the fstab entry for "
            f"{mountpoint} is not what systemd is acting on"
        )


def test_mount_options_carry_no_duplicate_or_contradictory_flags(host):
    """`boot: false` APPENDS noauto to whatever `mount_opts` already says.

    So declaring noauto in mount_opts as well yields it twice in one
    options field, which systemd's fstab parsing and strict validators
    reject -- and the duplicate survives re-converges because the module
    compares the whole string.
    """
    mountpoints = _managed_mountpoints(host)
    assert mountpoints, "no role-managed fstab entries to check"

    for mountpoint in mountpoints:
        options = _fstab_options(host, mountpoint)
        for flag in ("noauto", "nofail", "auto", "defaults"):
            assert options.count(flag) <= 1, (
                f"{mountpoint} repeats {flag!r} in its options: {options}"
            )
        assert not ("auto" in options and "noauto" in options), (
            f"{mountpoint} declares both auto and noauto: {options}"
        )


def test_plain_volume_boot_and_mount_opts_are_honoured(host):
    runtime = _fstab_options(host, "/srv/plain")
    assert runtime.count("noauto") == 1
    assert runtime.count("nofail") == 1
    assert "auto" not in runtime

    booted = _fstab_options(host, "/srv/plainboot")
    assert "noauto" not in booted
    assert "nofail" in booted


def test_externally_managed_metrics_directory_is_unchanged(host):
    directory = host.file("/var/lib/node_exporter/textfile_collector")
    assert directory.is_directory
    assert directory.mode == 0o2775


def test_metrics_timer_and_output(host):
    assert host.run("systemctl is-enabled lvm-vg-metrics.timer").stdout.strip() == "enabled"
    assert host.run("systemctl is-active lvm-vg-metrics.timer").stdout.strip() == "active"
    assert host.run("systemctl start lvm-vg-metrics.service").rc == 0

    metrics = host.file("/var/lib/node_exporter/textfile_collector/lvm_vg.prom")
    assert metrics.exists
    assert 'lvm_expected_vg_present{vg="molecule_vg"} 1' in metrics.content_string
    assert (
        'lvm_expected_mapper_present{vg="molecule_vg",'
        'lv="encrypted-crypto",mapper="encrypted"} 1'
        in metrics.content_string
    )
    assert "lvm_metrics_scrape_success 1" in metrics.content_string
