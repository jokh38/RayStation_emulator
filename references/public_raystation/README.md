# Pinned public RayStation reference code

Five exact upstream source files from three MIT-licensed upstream repositories are archived with their associated copyright and permission notices. See [catalog and hashes](../../docs/PUBLIC_SCRIPT_CATALOG.md). These are study inputs, not packaged emulator modules and not clinical software validated by this repository.

- PAM-BAM: geometry and static photon control point evidence.
- RTViewer: Windows/clinic-bound patient, CT, dose and ROI export evidence. Do not execute against a real database or on a host holding clinical files.
- Satoru Sugimoto: three IronPython/WPF evidence files. Their original dependencies and companion files are not necessarily present here; refer to the pinned repository for them.

Use the static audit tool before adapting a script. The emulator runner starts a child process but **is not a security sandbox**. Do not run third-party scripts against a real RayStation session, with patient data or with network/credential access as part of this corpus workflow. No third-party GUI or clinical script was launched for this update.
