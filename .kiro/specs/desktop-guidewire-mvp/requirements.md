# Requirements Document

## Introduction

This spec covers the **first milestone** of the Physics-Based Cerebrovascular Intervention VR Simulator graduation project: a **desktop, mouse-controlled guidewire simulation MVP**. Its purpose is to de-risk the hardest part of the whole system (the real-time physics core) before layering VR, haptics, and clinical UI on top.

The MVP loads a preprocessed 3D cerebrovascular mesh, spawns a physics-based virtual guidewire simulated with SOFA + BeamAdapter (Cosserat/Kirchhoff rod), and lets a user push, retract, and rotate the guidewire using only a mouse and keyboard. The user sees the guidewire deform, contact the vessel wall, and can read out basic performance metrics after each run.

This milestone deliberately excludes: VR head-mounted display, haptic force-feedback devices, fluoroscopy/DSA rendering, patient CT segmentation pipeline, multi-user support, and cloud deployment. Those are separate specs.

### Success Definition

The MVP is considered successful when a first-time user, given a five-minute verbal introduction, can:
- launch the application on a Windows 10/11 laptop with an RTX 3060-class GPU,
- pick a preloaded vessel model,
- navigate the guidewire from an aortic-arch entry point to the middle cerebral artery M1 segment,
- see wall-contact events highlighted in real time,
- read a summary of procedure time, contact count, and path length after the run.

### Scope Boundaries

**In scope**
- Mouse + keyboard control of one guidewire (no catheter for MVP)
- One preloaded vessel model (`.stl`) shipped with the app
- SOFA + BeamAdapter physics core, headless Python runtime
- Simple desktop 3D viewer (Python + PyVista or SOFA's built-in Qt viewer)
- Basic run metrics recorded to a local SQLite file
- Windows 10/11 target OS
- Single-user, single-session

**Out of scope for this spec**
- VR headset support
- Haptic devices
- DSA / fluoroscopy visual style
- Patient CT segmentation
- Catheter (only guidewire in MVP)
- Multi-user, remote deployment, curriculum manager

## Requirements

### Requirement 1: Vessel Model Loading

**User Story:** As a user, I want the application to load a preloaded 3D cerebrovascular mesh at startup, so that I have a fixed anatomical environment to practice in without any preprocessing on my part.

#### Acceptance Criteria

1. WHEN the application launches THEN the system SHALL load a bundled `.stl` vessel mesh from the `assets/vessels/` directory
2. IF the bundled mesh file is missing or unreadable THEN the system SHALL display a clear error message identifying the expected path AND exit with a non-zero code
3. WHEN the vessel mesh is loaded THEN the system SHALL display it as a semi-transparent 3D surface in the viewer within 3 seconds
4. WHEN the vessel mesh is loaded THEN the system SHALL register it as a rigid collision surface in the physics engine
5. WHERE the vessel mesh contains more than 100,000 triangles THE system SHALL automatically decimate it to below that threshold before use to preserve real-time performance

### Requirement 2: Guidewire Physics Simulation

**User Story:** As a user, I want to see a virtual guidewire that bends, twists, and buckles like a real one, so that navigation feels physically believable.

#### Acceptance Criteria

1. WHEN the application starts THEN the system SHALL instantiate a single guidewire modeled as a Cosserat/Kirchhoff rod using SOFA BeamAdapter
2. WHEN the guidewire is instantiated THEN the system SHALL apply guidewire material parameters (bending stiffness, torsional stiffness, radius, density) sourced from published literature for a standard 0.014-inch neurointerventional guidewire
3. WHILE the simulation is running THE system SHALL advance the physics at a fixed timestep of no more than 16 ms (60 Hz) or better
4. WHEN the guidewire tip contacts the vessel wall THEN the system SHALL compute a normal contact force and prevent penetration
5. WHEN the guidewire is bent past a plausible curvature THEN the system SHALL remain numerically stable and SHALL NOT explode, oscillate uncontrollably, or drop below 30 Hz
6. WHERE the physics step exceeds its budget THE system SHALL log a warning without freezing the UI

### Requirement 3: Mouse-Based Insertion Control

**User Story:** As a user, I want to push and pull the guidewire using the mouse, so that I can navigate without any specialized hardware.

#### Acceptance Criteria

1. WHEN the user scrolls the mouse wheel forward THEN the system SHALL advance the guidewire proximal end by 1 mm per scroll notch (configurable)
2. WHEN the user scrolls the mouse wheel backward THEN the system SHALL retract the guidewire proximal end by 1 mm per scroll notch
3. WHEN the user holds the middle mouse button AND drags vertically THEN the system SHALL continuously advance or retract the guidewire proportionally to drag distance
4. IF the user attempts to retract past the guidewire origin THEN the system SHALL clamp at the origin and take no further retraction action
5. WHEN input is received THEN the system SHALL translate it into a boundary-condition update at the guidewire's proximal node within one physics step

### Requirement 4: Mouse-Based Rotation Control

**User Story:** As a user, I want to twist the guidewire around its long axis using the mouse, so that I can steer the pre-curved tip at vessel bifurcations.

#### Acceptance Criteria

1. WHEN the user holds the right mouse button AND drags horizontally THEN the system SHALL rotate the guidewire proximal end about its long axis proportionally to drag distance
2. WHEN rotation is applied THEN the system SHALL propagate torsion through the guidewire per the Cosserat rod model
3. WHERE the user presses the R key THE system SHALL reset the guidewire rotation to its initial orientation
4. WHEN rotation is applied THEN the visible pre-curved tip SHALL update its orientation within 33 ms

### Requirement 5: Camera and Viewport Control

**User Story:** As a user, I want to orbit, pan, and zoom the 3D view, so that I can inspect the anatomy and guidewire from any angle.

#### Acceptance Criteria

1. WHEN the user holds the left mouse button AND drags THEN the system SHALL orbit the camera around the vessel model
2. WHEN the user holds Shift AND drags with the left mouse button THEN the system SHALL pan the camera in the view plane
3. WHEN the user presses the F key THEN the system SHALL frame the camera to fit the entire vessel model in view
4. WHEN the user presses the T key THEN the system SHALL frame the camera to follow the guidewire tip
5. WHERE the T key is toggled on THE system SHALL keep the guidewire tip centered until toggled off

### Requirement 6: Collision Feedback

**User Story:** As a user, I want to see when the guidewire touches the vessel wall, so that I can learn to navigate more gently.

#### Acceptance Criteria

1. WHEN the guidewire contacts the vessel wall THEN the system SHALL highlight the contact region in a distinct color for at least 200 ms
2. WHEN a new contact begins THEN the system SHALL play a short audio cue (optional, mutable in settings)
3. WHILE contact is sustained THE system SHALL display a live contact-force magnitude readout in the HUD
4. WHEN a contact ends THEN the system SHALL fade the highlight back to the default vessel color within 500 ms

### Requirement 7: Run Metrics Recording

**User Story:** As a user, I want to see basic performance metrics after each run, so that I can track improvement across attempts.

#### Acceptance Criteria

1. WHEN the user presses the Space key to start a run THEN the system SHALL begin recording metrics AND display an in-view "recording" indicator
2. WHEN the user presses the Space key again to end a run THEN the system SHALL stop recording AND display a summary panel
3. WHEN a run is recorded THEN the system SHALL capture procedure time, total wall-contact events, cumulative contact force, insertion path length, and guidewire tip trajectory as sampled 10 Hz
4. WHEN a run ends THEN the system SHALL persist the metrics to a local SQLite database at `data/runs.db`
5. WHEN the summary panel is displayed THEN the system SHALL offer an option to export the run to a CSV file

### Requirement 8: Performance and Stability

**User Story:** As a user on a mid-range gaming laptop, I want the simulation to run smoothly, so that interaction feels responsive and I trust the physics.

#### Acceptance Criteria

1. WHEN running on a Windows 10/11 machine with an RTX 3060-class GPU and 16 GB RAM THEN the system SHALL sustain rendering at 60 fps or better AND physics at 60 Hz or better under typical guidewire-in-vessel load
2. IF the physics step misses its budget for more than 10 consecutive steps THEN the system SHALL adaptively reduce guidewire node count OR reduce collision resolution AND log the degradation
3. WHEN the application runs for at least 30 minutes of continuous use THEN the system SHALL NOT leak more than 200 MB of memory
4. WHEN the user closes the window THEN the system SHALL shut down all threads AND flush any pending metrics writes within 3 seconds

### Requirement 9: Configuration and Reproducibility

**User Story:** As a developer, I want to change simulation parameters without recompiling, so that I can tune the model and reproduce experiments.

#### Acceptance Criteria

1. WHEN the application starts THEN the system SHALL load simulation parameters from a `config.yaml` file
2. WHERE `config.yaml` is missing THE system SHALL fall back to hardcoded defaults AND log the fallback
3. WHEN `config.yaml` is present THEN the system SHALL expose at minimum: guidewire length, guidewire radius, node count, bending stiffness, torsional stiffness, timestep, insertion speed scale, rotation speed scale, and vessel mesh path
4. WHEN metrics are persisted THEN the system SHALL also persist a snapshot of the active `config.yaml` alongside each run record for reproducibility

### Requirement 10: Documentation and Onboarding

**User Story:** As a first-time user or reviewer (thesis advisor, defense committee), I want clear instructions to run the demo, so that I can evaluate it without needing the author present.

#### Acceptance Criteria

1. WHEN the repository is cloned THEN the top-level `README.md` SHALL contain OS requirements, install steps, and a "run the demo" command that works verbatim
2. WHEN the demo is launched for the first time THEN the system SHALL display an in-app onboarding overlay showing all mouse and keyboard bindings
3. WHERE the user presses H THE system SHALL toggle a help overlay listing all controls
4. WHEN the user completes their first run THEN the system SHALL prompt them to save or discard the run

## Open Questions

These are decisions to lock down before or during the design phase; they are called out here so nothing quietly slips through:

1. **Viewer choice**: SOFA's built-in Qt `runSofa` viewer (zero extra work, ugly) vs. custom Python + PyVista viewer (nicer, ~1 week extra) vs. Unity desktop mode (reusable later for VR, ~2 weeks extra). Recommendation: **PyVista** for MVP, then swap to Unity when adding VR.
2. **Vessel model source**: which public dataset for the shipped MVP mesh — IntrA, CADA, or a hand-crafted simplified aortic-arch-to-MCA model? Recommendation: hand-crafted simplified model for MVP determinism, real patient mesh in a later spec.
3. **Guidewire material parameters**: exact numeric values (Young's modulus, Poisson ratio, radius) — pick one published paper as the reference. Recommendation: Duriez et al. 2006 or Comas et al. 2010.
4. **SOFA runtime binding**: use `SofaPython3` embedded in `runSofa`, or launch SOFA as a subprocess and drive it via ZeroMQ. Recommendation: `SofaPython3` for MVP, ZeroMQ split when the viewer moves to Unity.

---

## Next Steps

Once you approve these requirements, I'll move on to `design.md`, which will cover:

- Concrete component diagram
- SOFA scene graph layout
- Mouse-input → boundary-condition mapping math
- Metrics data model (SQLite schema)
- Directory and package structure
- Setup and dependency pinning

Please review and let me know:
- Any user story to add, remove, or reword
- Any acceptance criterion that feels wrong or unclear
- Your call on the four Open Questions above (or leave them for the design phase)
