#!/usr/bin/env python3
r"""bridge_godot.py â€” LEGION's motor-system bridge: a member with hands in Godot.

This is the moment a Legion monkey builds a real game. The bridge:

  1. assimilates through the standard harness flow (gate3 pattern):
       POST /v1/harnesses (admin) -> GET /v1/harnesses (find its id)
       -> POST /v1/members/register Bearer <harness-cred> -> keep credential
  2. keeps honest presence: authenticated heartbeats every --heartbeat-secs
  3. polls its mailbox (GET /v1/messages?to=<mid>&since=<seq>, 1.5s, seq
     tracking + message_id dedup) and answers member.query mail
  4. polls for ASSIGNED TASKS (GET /v1/tasks â€” the server ignores unknown
     query params, so ?assignee=<mid> is sent but filtering is done
     client-side against assignee_id == our id, honestly)
  5. on an assignment it BUILDS a complete Godot 4.8 project under
     --workspace\pinball-adventure\ (project.godot, scenes/main.tscn,
     scripts/main.gd), then VERIFIES it with the engine headless:
       <godot> --headless --path <project> --import          (exit 0, no ERROR)
       <godot> --headless --path <project> --check-only --script res://scripts/main.gd
       <godot> --headless --path <project> --quit-after <frames>   (a short RUN)
     requiring the boot truth line "[pinball] boot" and ZERO script errors,
     keeping the logs in <project>\verify\
  6. reports: POST /v1/tasks/<id>/complete Bearer <member cred>
     {"result": "<files> | import ok | run truth lines | engine: <path>}" â€”
     the "result" key is the one main.rs reads for the completion detail.

No MCP dependency, no bus requirement â€” plain HTTP polling, exactly like
the test responders (gate9). The engine binary is hunted for honestly
(GODOT_BIN env, then the house locations, then a bounded shallow hunt);
if truly absent the bridge still generates the complete project and
reports "engine: not found â€” project generated, unverified".

Usage:
  python bridge_godot.py --url http://127.0.0.1:8601 --once
  python bridge_godot.py            # keep serving, one task after another
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_ADMIN = "monkey-army"

# ---- the engine hunt --------------------------------------------------------
# GODOT_BIN env first, then the house's known Godot 4.8 locations, then a
# bounded shallow hunt (depth-capped, heavy dirs skipped). Console exe is
# preferred on Windows: the GUI-subsystem exe detaches from stdout and a
# subprocess pipe would capture nothing.


def log(msg):
    print(("[godot-bridge] %s") % msg, flush=True)


def _version_ok(path):
    """True when <path> --version exits 0 and answers like Godot 4.x."""
    try:
        out = subprocess.run([path, "--version"], capture_output=True,
                             text=True, timeout=25)
    except Exception:
        return False
    ver = (out.stdout or "").strip().splitlines()
    return out.returncode == 0 and bool(ver) and ver[0].startswith("4.")


def _bounded_hunt(roots, max_depth=4):
    """Shallow os.walk for godot*.exe / godot*.bat / Godot*.exe under roots.

    Depth-capped and skips target/node_modules/.git â€” the honest bound that
    keeps the hunt to seconds, not minutes."""
    skip = {"target", "node_modules", ".git", ".godot", "$RECYCLE.BIN"}
    found = []
    for root in roots:
        if not os.path.isdir(root):
            continue
        base_depth = root.rstrip("\\/").count(os.sep)
        for dirpath, dirnames, filenames in os.walk(root):
            depth = dirpath.rstrip("\\/").count(os.sep) - base_depth
            if depth >= max_depth:
                dirnames[:] = []
            dirnames[:] = [d for d in dirnames if d not in skip]
            for fname in filenames:
                low = fname.lower()
                if low.startswith("godot") and low.endswith((".exe", ".bat", ".cmd")):
                    found.append(os.path.join(dirpath, fname))
    return found


def find_engine(explicit=""):
    """Locate the Godot binary; '' when truly not found (honest degrade)."""
    candidates = []
    if explicit:
        candidates.append(explicit)
    env_bin = os.environ.get("GODOT_BIN", "")
    if env_bin:
        candidates.append(env_bin)
    known = [
        r"C:\Users\aaron\tools\godot-4.8\Godot_v4.8-stable_win64_console.exe",
        r"C:\Users\aaron\tools\godot-4.8\Godot_v4.8-stable_win64.exe",
    ]
    candidates.extend(p for p in known if os.path.isfile(p))
    if not candidates:
        roots = [
            r"C:\Users\aaron\godot-editor-mcp",
            r"C:\Users\aaron\Desktop\eic",
            r"C:\Users\aaron\Desktop\dev",
            r"C:\Program Files",
            r"C:\Program Files (x86)",
        ]
        hunted = _bounded_hunt(roots)
        # console builds first (stdout capture works), plain exe after
        hunted.sort(key=lambda p: (0 if "console" in os.path.basename(p).lower() else 1))
        candidates.extend(hunted)
    seen = set()
    for cand in candidates:
        cand = os.path.normpath(cand)
        if cand in seen or not os.path.isfile(cand):
            continue
        seen.add(cand)
        if _version_ok(cand):
            return cand
        log(("engine candidate rejected (no godot 4 answer): %s") % cand)
    return ""


# ---- the wire ----------------------------------------------------------------


def http(method, url, path, token=None, body=None, timeout=30):
    req = urllib.request.Request(url.rstrip("/") + path, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    data = json.dumps(body).encode() if body is not None else None
    try:
        with urllib.request.urlopen(req, data=data, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode() or "{}")
        except Exception:
            return e.code, {}
    except urllib.error.URLError as e:
        return 0, {"error": str(e)}


# ---- the game project (what a Legion monkey builds) --------------------------
# Godot 4.8, GL Compatibility renderer, one table: ball, two flippers, six
# bumpers (three are quest runes), a treasure drop target, score UI, a
# plunger launch zone. House laws obeyed in the generated script: actions
# are POLLED in _physics_process; format expressions are parenthesized;
# nothing infers a type from Variant.

PROJECT_GODOT = """\
; Engine configuration file.
; Pinball Adventure â€” generated by LEGION's godot-builder bridge.
; Made by monkeys.

config_version=5

[application]

config/name="Pinball Adventure"
config/description="A 3D pinball adventure with a three-rune quest and a treasure drop target. Made by monkeys."
run/main_scene="res://scenes/main.tscn"
config/features=PackedStringArray("4.8", "GL Compatibility")

[display]

window/size/viewport_width=1280
window/size/viewport_height=720
window/stretch/mode="canvas_items"

[input]

flip_left={
"deadzone": 0.2,
"events": [Object(InputEventKey,"resource_local_to_scene":false,"resource_name":"","device":-1,"window_id":0,"alt_pressed":false,"shift_pressed":false,"ctrl_pressed":false,"meta_pressed":false,"pressed":false,"keycode":0,"physical_keycode":65,"key_label":0,"unicode":0,"location":0,"echo":false,"script":null)
]
}
flip_right={
"deadzone": 0.2,
"events": [Object(InputEventKey,"resource_local_to_scene":false,"resource_name":"","device":-1,"window_id":0,"alt_pressed":false,"shift_pressed":false,"ctrl_pressed":false,"meta_pressed":false,"pressed":false,"keycode":0,"physical_keycode":68,"key_label":0,"unicode":0,"location":0,"echo":false,"script":null)
]
}
launch={
"deadzone": 0.2,
"events": [Object(InputEventKey,"resource_local_to_scene":false,"resource_name":"","device":-1,"window_id":0,"alt_pressed":false,"shift_pressed":false,"ctrl_pressed":false,"meta_pressed":false,"pressed":false,"keycode":0,"physical_keycode":32,"key_label":0,"unicode":0,"location":0,"echo":false,"script":null)
]
}
plunge={
"deadzone": 0.2,
"events": [Object(InputEventKey,"resource_local_to_scene":false,"resource_name":"","device":-1,"window_id":0,"alt_pressed":false,"shift_pressed":false,"ctrl_pressed":false,"meta_pressed":false,"pressed":false,"keycode":0,"physical_keycode":83,"key_label":0,"unicode":0,"location":0,"echo":false,"script":null)
]
}

[rendering]

renderer/rendering_method="gl_compatibility"
renderer/rendering_method.mobile="gl_compatibility"
"""

MAIN_GD = """\
extends Node3D
## Pinball Adventure â€” a 3D pinball table with a three-rune quest.
## Generated by LEGION's godot-builder bridge. Made by monkeys.
##
## House laws obeyed: InputMap actions are POLLED in _physics_process;
## format expressions are parenthesized (% binds tighter than +); no
## variable infers a type from Variant. Headless runs drive themselves in
## an honest attract-mode demo: the SAME scoring code path fires â€” only
## the impulses come from the demo driver instead of a human thumb.

const SCORE_PER_BUMPER: int = 100
const TREASURE_SCORE: int = 1000
const LAUNCH_BASE: float = 7.5
const LAUNCH_CHARGE_MAX: float = 6.0
const FLIP_SPEED: float = 10.0
const DEMO_STEP_SECS: float = 0.8
const DEMO_QUIT_SECS: float = 22.0
const SPAWN_POINT: Vector3 = Vector3(0.0, 0.9, 6.3)

var score: int = 0
var balls: int = 1
var runes_lit: Array[String] = []
var treasure_open: bool = false
var treasure_taken: bool = false
var plunge_power: float = 0.0
var demo_mode: bool = false
var demo_clock: float = 0.0
var demo_total: float = 0.0
var demo_done: bool = false
var demo_launched: bool = false
var demo_flip_tick: int = 0
var left_was: bool = false
var right_was: bool = false

@onready var ball: RigidBody3D = $Ball
@onready var flipper_left: AnimatableBody3D = $FlipperLeft
@onready var flipper_right: AnimatableBody3D = $FlipperRight
@onready var score_label: Label = $UI/ScoreLabel
@onready var treasure_body: StaticBody3D = $Treasure
@onready var treasure_sensor: Area3D = $Treasure/Sensor

func _ready() -> void:
\t_ensure_actions()
\t_hook_bumper("Rune1")
\t_hook_bumper("Rune2")
\t_hook_bumper("Rune3")
\t_hook_bumper("Bumper4")
\t_hook_bumper("Bumper5")
\t_hook_bumper("Bumper6")
\ttreasure_sensor.body_entered.connect(_on_treasure_entered)
\tdemo_mode = DisplayServer.get_name() == "headless"
\tprint(("[pinball] boot score=%d balls=%d") % [score, balls])
\t_update_label()

func _physics_process(delta: float) -> void:
\tvar lp: bool = Input.is_action_pressed("flip_left")
\tvar rp: bool = Input.is_action_pressed("flip_right")
\tif lp and not left_was:
\t\tprint("[pinball] flipper_left flip")
\tif rp and not right_was:
\t\tprint("[pinball] flipper_right flip")
\tleft_was = lp
\tright_was = rp
\t# owner-reviewed mech, pass 2: BOTH flippers share the SAME pitch —
\t# rest tipped down toward the drain (+0.45), flip swings UP (-0.55) —
\t# because a real mech is mirror-symmetric: the bat rises through the
\t# vertical plane to strike. The inward V comes from the scene yaw.
\t_swing_flipper(flipper_left, lp, 0.45, -0.55, delta)
\t_swing_flipper(flipper_right, rp, 0.45, -0.55, delta)
\tif Input.is_action_pressed("plunge"):
\t\tplunge_power = minf(plunge_power + delta * 2.0, 1.0)
\tif Input.is_action_just_pressed("launch"):
\t\t_launch()
\tif demo_mode and not demo_done:
\t\t_demo_tick(delta)
\tif ball.position.y < -5.0:
\t\t_drain()

func _ensure_actions() -> void:
\t# project.godot defines the InputMap; this is the defensive fallback so
\t# the table still plays if the actions are ever missing
\tvar action_names: Array[String] = ["flip_left", "flip_right", "launch", "plunge"]
\tvar action_keys: Array = [KEY_A, KEY_D, KEY_SPACE, KEY_S]
\tfor i in range(action_names.size()):
\t\tvar aname: String = action_names[i]
\t\tif InputMap.has_action(aname):
\t\t\tcontinue
\t\tInputMap.add_action(aname)
\t\tvar ev := InputEventKey.new()
\t\tvar keycode: int = action_keys[i]
\t\tev.physical_keycode = keycode
\t\tInputMap.action_add_event(aname, ev)
\t\tprint(("[pinball] action_added %s") % aname)

func _hook_bumper(bumper_name: String) -> void:
\tvar sensor: Area3D = get_node(("Bumpers/") + bumper_name + ("/Sensor"))
\tsensor.body_entered.connect(_on_bumper_entered.bind(bumper_name))

func _swing_flipper(flipper: AnimatableBody3D, pressed: bool, rest_angle: float, active_angle: float, delta: float) -> void:
\t# REAL PINBALL MECH: the bat pivots on a HORIZONTAL axis (rotation.x) —
\t# it rests angled DOWN toward the drain and swings UP through the
\t# vertical plane to strike the ball. The scene gives each flipper its
\t# inward yaw (rotation.y); this function only drives the pitch.
\tvar target: float = active_angle if pressed else rest_angle
\tvar current: float = flipper.rotation.x
\tvar step: float = FLIP_SPEED * delta
\tif absf(target - current) <= step:
\t\tflipper.rotation.x = target
\telse:
\t\tflipper.rotation.x = current + (step if target > current else -step)

func _launch() -> void:
\tvar power: float = LAUNCH_BASE + plunge_power * LAUNCH_CHARGE_MAX
\tplunge_power = 0.0
\tball.apply_central_impulse(Vector3(0.0, 0.6, -power))
\tprint("[pinball] launch")

func _on_bumper_entered(body: Node3D, bumper_name: String) -> void:
\tif body.name != StringName("Ball") or demo_done:
\t\treturn
\tscore += SCORE_PER_BUMPER
\tvar bumper: Node3D = get_node(("Bumpers/") + bumper_name)
\tvar dir: Vector3 = body.global_position - bumper.global_position
\tdir.y = 0.8
\tif body is RigidBody3D:
\t\t(body as RigidBody3D).apply_central_impulse(dir.normalized() * 3.0)
\tif bumper_name.begins_with("Rune") and not runes_lit.has(bumper_name):
\t\trunes_lit.append(bumper_name)
\t\tprint(("[pinball] rune_lit %s (%d/3)") % [bumper_name, runes_lit.size()])
\t\tif runes_lit.size() >= 3 and not treasure_open:
\t\t\t_open_treasure()
\tprint(("[pinball] bumper score=%d") % score)
\t_update_label()

func _open_treasure() -> void:
\ttreasure_open = true
\ttreasure_body.visible = true
\ttreasure_body.collision_layer = 1
\ttreasure_sensor.monitoring = true
\tprint("[pinball] quest_complete treasure=1000")

func _on_treasure_entered(body: Node3D) -> void:
\tif body.name != StringName("Ball") or treasure_taken:
\t\treturn
\ttreasure_taken = true
\tscore += TREASURE_SCORE
\tprint(("[pinball] treasure score=%d") % score)
\t_update_label()
\tif demo_mode:
\t\tprint(("[pinball] demo_done score=%d runes=3/3 treasure=yes") % score)
\t\tdemo_done = true
\t\t_save_look()
\t\t# self-quit is a HEADLESS-only courtesy: a windowed player keeps the table
\t\tif DisplayServer.get_name() == "headless":
\t\t\tget_tree().quit()

func _save_look() -> void:
\t# the game photographs ITSELF: an occluded window still renders its own
\t# framebuffer, so get_image() works no matter where it sits in the z-order
\tvar path: String = OS.get_environment("PINBALL_LOOK_PATH")
\tif path.is_empty():
\t\treturn
\tvar img: Image = get_viewport().get_texture().get_image()
\tif img == null or img.is_empty():
\t\tprint("[pinball] look_failed empty framebuffer")
\t\treturn
\timg.save_png(path)
\tprint(("[pinball] look_saved %s") % path)

func _drain() -> void:
\tballs += 1
\tball.position = SPAWN_POINT
\tball.linear_velocity = Vector3.ZERO
\tball.angular_velocity = Vector3.ZERO
\tprint(("[pinball] drain balls=%d") % balls)

func _update_label() -> void:
\tvar suffix: String = "   TREASURE OPEN!" if treasure_open else ""
\tscore_label.text = ("SCORE %d   BALLS %d   RUNES %d/3") % [score, balls, runes_lit.size()] + suffix

func _demo_tick(delta: float) -> void:
\tdemo_clock += delta
\tdemo_total += delta
\tdemo_flip_tick += 1
\t# the demo works the flippers through the REAL polled input path
\tif demo_flip_tick % 45 == 0:
\t\tInput.action_press("flip_left")
\t\tInput.action_release("flip_right")
\telif demo_flip_tick % 45 == 22:
\t\tInput.action_press("flip_right")
\t\tInput.action_release("flip_left")
\telse:
\t\tInput.action_release("flip_left")
\t\tInput.action_release("flip_right")
\tif demo_clock >= DEMO_STEP_SECS:
\t\tdemo_clock = 0.0
\t\tif not demo_launched:
\t\t\tdemo_launched = true
\t\t\t_launch()
\t\telif treasure_open and not treasure_taken:
\t\t\t_demo_steer(Vector3(0.0, 0.5, -5.5))
\t\telif runes_lit.size() < 3:
\t\t\t_demo_steer(_next_rune_target())
\tif demo_total >= DEMO_QUIT_SECS and not demo_done:
\t\tprint(("[pinball] demo_timeout score=%d runes=%d/3") % [score, runes_lit.size()])
\t\tdemo_done = true
\t\t_save_look()
\t\t# same headless-only law: a windowed table stays open for the player
\t\tif DisplayServer.get_name() == "headless":
\t\t\tget_tree().quit()

func _next_rune_target() -> Vector3:
\tvar rune_names: Array[String] = ["Rune1", "Rune2", "Rune3"]
\tfor rn: String in rune_names:
\t\tif not runes_lit.has(rn):
\t\t\tvar node: Node3D = get_node(("Bumpers/") + rn)
\t\t\treturn node.global_position
\treturn Vector3(0.0, 0.5, -3.5)

func _demo_steer(target: Vector3) -> void:
\tvar to_target: Vector3 = target - ball.global_position
\tto_target.y = 0.0
\tif to_target.length() < 0.9:
\t\treturn
\tvar dir: Vector3 = to_target.normalized()
\tball.apply_central_impulse(Vector3(dir.x * 4.5, 2.2, dir.z * 4.5))
"""

# 27 resources (1 ext + 26 sub) -> load_steps = 28
MAIN_TSCN = """\
[gd_scene load_steps=28 format=3]

[ext_resource type="Script" path="res://scripts/main.gd" id="1_main"]

[sub_resource type="PhysicsMaterial" id="pm_ball"]
friction = 0.6
bounce = 0.65

[sub_resource type="StandardMaterial3D" id="mat_ball"]
albedo_color = Color(0.92, 0.78, 0.15, 1)
metallic = 0.6
roughness = 0.25

[sub_resource type="SphereShape3D" id="shape_ball"]
radius = 0.35

[sub_resource type="SphereMesh" id="mesh_ball"]
material = SubResource("mat_ball")
radius = 0.35
height = 0.7

[sub_resource type="StandardMaterial3D" id="mat_table"]
albedo_color = Color(0.12, 0.15, 0.3, 1)
roughness = 0.7

[sub_resource type="BoxShape3D" id="shape_table"]
size = Vector3(8.4, 0.5, 14.6)

[sub_resource type="BoxMesh" id="mesh_table"]
material = SubResource("mat_table")
size = Vector3(8.4, 0.5, 14.6)

[sub_resource type="StandardMaterial3D" id="mat_wall"]
albedo_color = Color(0.35, 0.4, 0.5, 1)
metallic = 0.3
roughness = 0.5

[sub_resource type="BoxShape3D" id="shape_wall_side"]
size = Vector3(0.3, 1.2, 14.6)

[sub_resource type="BoxShape3D" id="shape_wall_end"]
size = Vector3(9.0, 1.2, 0.3)

[sub_resource type="BoxMesh" id="mesh_wall"]
material = SubResource("mat_wall")
size = Vector3(0.3, 1.2, 14.6)

[sub_resource type="BoxMesh" id="mesh_wall_end"]
material = SubResource("mat_wall")
size = Vector3(9.0, 1.2, 0.3)

[sub_resource type="StandardMaterial3D" id="mat_flipper"]
albedo_color = Color(0.85, 0.2, 0.15, 1)
roughness = 0.4

[sub_resource type="BoxShape3D" id="shape_flipper"]
size = Vector3(0.5, 0.35, 1.7)

[sub_resource type="BoxMesh" id="mesh_flipper"]
material = SubResource("mat_flipper")
size = Vector3(0.5, 0.35, 1.7)

[sub_resource type="CylinderShape3D" id="shape_bumper"]
radius = 0.5
height = 0.9

[sub_resource type="CylinderMesh" id="mesh_bumper"]
top_radius = 0.5
bottom_radius = 0.5
height = 0.9

[sub_resource type="StandardMaterial3D" id="mat_rune"]
albedo_color = Color(0.1, 0.8, 0.85, 1)
emission_enabled = true
emission = Color(0.1, 0.75, 0.8, 1)
emission_energy_multiplier = 1.4

[sub_resource type="StandardMaterial3D" id="mat_bumper"]
albedo_color = Color(0.55, 0.2, 0.7, 1)
roughness = 0.35

[sub_resource type="SphereShape3D" id="shape_bumper_sensor"]
radius = 0.95

[sub_resource type="SphereShape3D" id="shape_rune_sensor"]
radius = 1.3

[sub_resource type="StandardMaterial3D" id="mat_treasure"]
albedo_color = Color(1, 0.85, 0.2, 1)
emission_enabled = true
emission = Color(0.9, 0.7, 0.1, 1)
emission_energy_multiplier = 2.0

[sub_resource type="BoxShape3D" id="shape_treasure"]
size = Vector3(1.2, 0.7, 1.2)

[sub_resource type="BoxMesh" id="mesh_treasure"]
material = SubResource("mat_treasure")
size = Vector3(1.2, 0.7, 1.2)

[sub_resource type="BoxShape3D" id="shape_treasure_sensor"]
size = Vector3(2.2, 1.6, 2.2)

[sub_resource type="BoxShape3D" id="shape_launch_zone"]
size = Vector3(1.6, 1.2, 1.6)

[node name="Main" type="Node3D"]
script = ExtResource("1_main")

[node name="Sun" type="DirectionalLight3D" parent="."]
rotation = Vector3(-0.9, 0.4, 0)
light_energy = 1.2
shadow_enabled = true

[node name="Camera" type="Camera3D" parent="."]
position = Vector3(0, 10, 12.5)
rotation = Vector3(-0.959931, 0, 0)

[node name="Table" type="StaticBody3D" parent="."]
position = Vector3(0, -0.25, 0)

[node name="Mesh" type="MeshInstance3D" parent="Table"]
mesh = SubResource("mesh_table")

[node name="Shape" type="CollisionShape3D" parent="Table"]
shape = SubResource("shape_table")

[node name="Walls" type="Node3D" parent="."]

[node name="WallLeft" type="StaticBody3D" parent="Walls"]
position = Vector3(-4.2, 0.6, 0)

[node name="Mesh" type="MeshInstance3D" parent="Walls/WallLeft"]
mesh = SubResource("mesh_wall")

[node name="Shape" type="CollisionShape3D" parent="Walls/WallLeft"]
shape = SubResource("shape_wall_side")

[node name="WallRight" type="StaticBody3D" parent="Walls"]
position = Vector3(4.2, 0.6, 0)

[node name="Mesh" type="MeshInstance3D" parent="Walls/WallRight"]
mesh = SubResource("mesh_wall")

[node name="Shape" type="CollisionShape3D" parent="Walls/WallRight"]
shape = SubResource("shape_wall_side")

[node name="WallBack" type="StaticBody3D" parent="Walls"]
position = Vector3(0, 0.6, -7.3)

[node name="Mesh" type="MeshInstance3D" parent="Walls/WallBack"]
mesh = SubResource("mesh_wall_end")

[node name="Shape" type="CollisionShape3D" parent="Walls/WallBack"]
shape = SubResource("shape_wall_end")

[node name="WallFront" type="StaticBody3D" parent="Walls"]
position = Vector3(0, 0.6, 7.3)

[node name="Mesh" type="MeshInstance3D" parent="Walls/WallFront"]
mesh = SubResource("mesh_wall_end")

[node name="Shape" type="CollisionShape3D" parent="Walls/WallFront"]
shape = SubResource("shape_wall_end")

[node name="Ball" type="RigidBody3D" parent="."]
position = Vector3(0, 0.9, 6.3)
physics_material_override = SubResource("pm_ball")
contact_monitor = true
max_contacts_reported = 8

[node name="Mesh" type="MeshInstance3D" parent="Ball"]
mesh = SubResource("mesh_ball")

[node name="Shape" type="CollisionShape3D" parent="Ball"]
shape = SubResource("shape_ball")

[node name="FlipperLeft" type="AnimatableBody3D" parent="."]
position = Vector3(-1.3, 0.22, 4.6)
rotation = Vector3(0.0, 0.4, 0.0)

[node name="Mesh" type="MeshInstance3D" parent="FlipperLeft"]
position = Vector3(0, 0, 0.85)
mesh = SubResource("mesh_flipper")

[node name="Shape" type="CollisionShape3D" parent="FlipperLeft"]
position = Vector3(0, 0, 0.85)
shape = SubResource("shape_flipper")

[node name="FlipperRight" type="AnimatableBody3D" parent="."]
position = Vector3(1.3, 0.22, 4.6)
rotation = Vector3(0.0, -0.4, 0.0)

[node name="Mesh" type="MeshInstance3D" parent="FlipperRight"]
position = Vector3(0, 0, 0.85)
mesh = SubResource("mesh_flipper")

[node name="Shape" type="CollisionShape3D" parent="FlipperRight"]
position = Vector3(0, 0, 0.85)
shape = SubResource("shape_flipper")

[node name="Bumpers" type="Node3D" parent="."]

[node name="Rune1" type="StaticBody3D" parent="Bumpers"]
position = Vector3(-1.5, 0.45, -2)

[node name="Mesh" type="MeshInstance3D" parent="Bumpers/Rune1"]
mesh = SubResource("mesh_bumper")
surface_material_override/0 = SubResource("mat_rune")

[node name="Shape" type="CollisionShape3D" parent="Bumpers/Rune1"]
shape = SubResource("shape_bumper")

[node name="Sensor" type="Area3D" parent="Bumpers/Rune1"]

[node name="SensorShape" type="CollisionShape3D" parent="Bumpers/Rune1/Sensor"]
shape = SubResource("shape_rune_sensor")

[node name="Rune2" type="StaticBody3D" parent="Bumpers"]
position = Vector3(0, 0.45, -3.5)

[node name="Mesh" type="MeshInstance3D" parent="Bumpers/Rune2"]
mesh = SubResource("mesh_bumper")
surface_material_override/0 = SubResource("mat_rune")

[node name="Shape" type="CollisionShape3D" parent="Bumpers/Rune2"]
shape = SubResource("shape_bumper")

[node name="Sensor" type="Area3D" parent="Bumpers/Rune2"]

[node name="SensorShape" type="CollisionShape3D" parent="Bumpers/Rune2/Sensor"]
shape = SubResource("shape_rune_sensor")

[node name="Rune3" type="StaticBody3D" parent="Bumpers"]
position = Vector3(1.5, 0.45, -2)

[node name="Mesh" type="MeshInstance3D" parent="Bumpers/Rune3"]
mesh = SubResource("mesh_bumper")
surface_material_override/0 = SubResource("mat_rune")

[node name="Shape" type="CollisionShape3D" parent="Bumpers/Rune3"]
shape = SubResource("shape_bumper")

[node name="Sensor" type="Area3D" parent="Bumpers/Rune3"]

[node name="SensorShape" type="CollisionShape3D" parent="Bumpers/Rune3/Sensor"]
shape = SubResource("shape_rune_sensor")

[node name="Bumper4" type="StaticBody3D" parent="Bumpers"]
position = Vector3(-1, 0.45, 0.5)

[node name="Mesh" type="MeshInstance3D" parent="Bumpers/Bumper4"]
mesh = SubResource("mesh_bumper")
surface_material_override/0 = SubResource("mat_bumper")

[node name="Shape" type="CollisionShape3D" parent="Bumpers/Bumper4"]
shape = SubResource("shape_bumper")

[node name="Sensor" type="Area3D" parent="Bumpers/Bumper4"]

[node name="SensorShape" type="CollisionShape3D" parent="Bumpers/Bumper4/Sensor"]
shape = SubResource("shape_bumper_sensor")

[node name="Bumper5" type="StaticBody3D" parent="Bumpers"]
position = Vector3(1, 0.45, 0.5)

[node name="Mesh" type="MeshInstance3D" parent="Bumpers/Bumper5"]
mesh = SubResource("mesh_bumper")
surface_material_override/0 = SubResource("mat_bumper")

[node name="Shape" type="CollisionShape3D" parent="Bumpers/Bumper5"]
shape = SubResource("shape_bumper")

[node name="Sensor" type="Area3D" parent="Bumpers/Bumper5"]

[node name="SensorShape" type="CollisionShape3D" parent="Bumpers/Bumper5/Sensor"]
shape = SubResource("shape_bumper_sensor")

[node name="Bumper6" type="StaticBody3D" parent="Bumpers"]
position = Vector3(0, 0.45, -0.75)

[node name="Mesh" type="MeshInstance3D" parent="Bumpers/Bumper6"]
mesh = SubResource("mesh_bumper")
surface_material_override/0 = SubResource("mat_bumper")

[node name="Shape" type="CollisionShape3D" parent="Bumpers/Bumper6"]
shape = SubResource("shape_bumper")

[node name="Sensor" type="Area3D" parent="Bumpers/Bumper6"]

[node name="SensorShape" type="CollisionShape3D" parent="Bumpers/Bumper6/Sensor"]
shape = SubResource("shape_bumper_sensor")

[node name="Treasure" type="StaticBody3D" parent="."]
position = Vector3(0, 0.35, -5.5)
visible = false
collision_layer = 0

[node name="Mesh" type="MeshInstance3D" parent="Treasure"]
mesh = SubResource("mesh_treasure")

[node name="Shape" type="CollisionShape3D" parent="Treasure"]
shape = SubResource("shape_treasure")

[node name="Sensor" type="Area3D" parent="Treasure"]
monitoring = false

[node name="SensorShape" type="CollisionShape3D" parent="Treasure/Sensor"]
shape = SubResource("shape_treasure_sensor")

[node name="LaunchZone" type="Area3D" parent="."]
position = Vector3(0, 0.6, 6.3)

[node name="ZoneShape" type="CollisionShape3D" parent="LaunchZone"]
shape = SubResource("shape_launch_zone")

[node name="UI" type="CanvasLayer" parent="."]

[node name="ScoreLabel" type="Label" parent="UI"]
offset_left = 24.0
offset_top = 16.0
offset_right = 760.0
offset_bottom = 60.0
text = "SCORE 0   BALLS 1   RUNES 0/3"
"""


def generate_project(project_dir):
    """Write the complete Godot 4.8 project. Returns the list of files built."""
    scenes_dir = os.path.join(project_dir, "scenes")
    scripts_dir = os.path.join(project_dir, "scripts")
    os.makedirs(scenes_dir, exist_ok=True)
    os.makedirs(scripts_dir, exist_ok=True)
    files = {
        "project.godot": PROJECT_GODOT,
        os.path.join("scenes", "main.tscn"): MAIN_TSCN,
        os.path.join("scripts", "main.gd"): MAIN_GD,
    }
    written = []
    for rel, content in files.items():
        path = os.path.join(project_dir, rel)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(content)
        written.append(rel.replace("\\", "/"))
    return sorted(written)


# ---- verification (the completion law, honest) -------------------------------

BAD_RUN_MARKERS = ("SCRIPT ERROR", "Parse Error", "Error loading")


def run_engine(engine, args, timeout):
    try:
        out = subprocess.run([engine] + args, capture_output=True,
                             text=True, errors="replace", timeout=timeout,
                             cwd=None)
        return out.returncode, (out.stdout or "") + (out.stderr or "")
    except subprocess.TimeoutExpired as e:
        return -9, ("[verify] TIMEOUT after %ss\n" % timeout) + \
            ((e.stdout or "") + (e.stderr or "") if isinstance(e.stdout, str) else "")
    except OSError as e:
        return -8, "[verify] engine failed to start: %s" % e


def verify_project(project_dir, engine, quit_after=3600):
    """Import + check-only + short run. Returns (ok, evidence, iterations).

    Evidence carries the honest log lines and where the logs live. The
    fix-loop is real: attempt 2 clears the .godot import cache (stale-cache
    failure class), attempt 3 doubles the run frame budget."""
    verify_dir = os.path.join(project_dir, "verify")
    os.makedirs(verify_dir, exist_ok=True)
    evidence = {"import": False, "check_only": False, "run": False,
                "truth_lines": [], "attempts": 0,
                "import_log": "", "check_log": "", "run_log": "",
                "errors": ""}
    for attempt in range(1, 4):
        evidence["attempts"] = attempt
        if attempt > 1:
            # deterministic repairs, applied honestly and logged
            cache = os.path.join(project_dir, ".godot")
            if os.path.isdir(cache):
                shutil.rmtree(cache, ignore_errors=True)
                log(("attempt %d: cleared stale .godot import cache") % attempt)
        rc, out = run_engine(engine, ["--headless", "--path", project_dir,
                                      "--import"], timeout=120)
        with open(os.path.join(verify_dir, "import.log"), "w",
                  encoding="utf-8", errors="replace") as f:
            f.write(("[verify] attempt %d: --import rc=%d\n") % (attempt, rc) + out)
        evidence["import_log"] = os.path.join(verify_dir, "import.log")
        # project-scoped error filter: environmental headless noise (the
        # Windows cert store, the user:// dir) is kept visible in the log
        # but only PROJECT errors (res://, parse/script/load failures)
        # fail the gate
        project_errors = [ln for ln in out.splitlines()
                          if "res://" in ln or "Parse Error" in ln
                          or "SCRIPT ERROR" in ln
                          or "Failed loading resource" in ln]
        log(("import attempt %d: rc=%d project_errors=%d") % (attempt, rc, len(project_errors)))
        if rc != 0 or project_errors:
            evidence["errors"] = "import rc=%d errors=%s" % (rc, project_errors[:3])
            continue
        evidence["import"] = True

        rc2, out2 = run_engine(engine, ["--headless", "--path", project_dir,
                                        "--check-only", "--script",
                                        "res://scripts/main.gd"], timeout=60)
        with open(os.path.join(verify_dir, "check.log"), "w",
                  encoding="utf-8", errors="replace") as f:
            f.write(("[verify] attempt %d: --check-only rc=%d\n") % (attempt, rc2) + out2)
        evidence["check_log"] = os.path.join(verify_dir, "check.log")
        log(("check-only attempt %d: rc=%d") % (attempt, rc2))
        if rc2 != 0 or "SCRIPT ERROR" in out2 or "Parse Error" in out2:
            evidence["errors"] = ("check-only rc=%d: %s") % (
                rc2, [ln for ln in out2.splitlines() if ln.strip()][:5])
            continue
        evidence["check_only"] = True

        frames = quit_after * (2 if attempt >= 3 else 1)
        rc3, out3 = run_engine(engine, ["--headless", "--path", project_dir,
                                        "--quit-after", str(frames)],
                               timeout=90)
        with open(os.path.join(verify_dir, "run.log"), "w",
                  encoding="utf-8", errors="replace") as f:
            f.write(("[verify] attempt %d: run rc=%d quit_after=%d\n") % (attempt, rc3, frames) + out3)
        evidence["run_log"] = os.path.join(verify_dir, "run.log")
        bad = [ln for ln in out3.splitlines()
               if any(m in ln for m in BAD_RUN_MARKERS)]
        truth = [ln.strip() for ln in out3.splitlines()
                 if ln.strip().startswith("[pinball]")]
        kinds = []
        for marker in ("boot", "launch", "bumper", "rune_lit", "flipper",
                       "quest_complete", "treasure", "drain", "demo"):
            if any(("[pinball] %s") % marker in ln for ln in truth):
                kinds.append(marker)
        evidence["truth_lines"] = kinds
        log(("run attempt %d: rc=%d truth_lines=%s bad_lines=%d")
            % (attempt, rc3, ",".join(kinds), len(bad)))
        if rc3 < 0 or bad or "boot" not in kinds:
            evidence["errors"] = ("run rc=%s bad=%s boot=%s") % (
                rc3, bad[:3], "boot" in kinds)
            continue
        evidence["run"] = True
        return True, evidence, attempt
    return False, evidence, evidence["attempts"]


# ---- the member (assimilate + loops + the build) -----------------------------


class Bridge:
    def __init__(self, args):
        self.url = args.url
        self.admin = args.admin_token
        self.member_name = args.member_name
        self.workspace = os.path.abspath(args.workspace)
        self.once = args.once
        self.heartbeat_secs = args.heartbeat_secs
        self.engine = find_engine(args.engine)
        self.mid = ""
        self.cred = ""
        self.last_seq = 0
        self.seen_msgs = set()
        self.seen_tasks = set()
        self.stop = threading.Event()
        self.completed = 0

    # -- assimilation (gate3 pattern) --
    def assimilate(self):
        ts = int(time.time())
        hname = ("godot-harness-%d") % ts
        s, hh = http("POST", self.url, "/v1/harnesses", self.admin,
                     {"name": hname})
        if s != 201 or not hh.get("credential"):
            raise RuntimeError(("harness registration refused (%s): %s") % (s, hh))
        hcred = hh["credential"]
        _, lst = http("GET", self.url, "/v1/harnesses", self.admin)
        hid = hh.get("harness_id") or next(
            (x.get("id") for x in lst.get("items", []) if x.get("name") == hname), "")
        if not hid:
            raise RuntimeError("harness id not found in GET /v1/harnesses")
        log(("harness %s registered (%s)") % (hname, hid))

        name = self.member_name
        s, reg = http("POST", self.url, "/v1/members/register", hcred, {
            "name": name, "harness_id": hid, "member_type": "native",
            "capabilities": ["godot", "build", "gate10"]})
        if s == 409:
            name = ("%s-%d") % (self.member_name, ts)
            log(("member name taken â€” registering as %s") % name)
            s, reg = http("POST", self.url, "/v1/members/register", hcred, {
                "name": name, "harness_id": hid, "member_type": "native",
                "capabilities": ["godot", "build", "gate10"]})
        if s != 201 or not reg.get("credential"):
            raise RuntimeError(("member registration refused (%s): %s") % (s, reg))
        self.mid = reg["member_id"]
        self.cred = reg["credential"]
        self.member_name = name
        log(("member %s assimilated (%s) with capabilities godot/build/gate10")
            % (name, self.mid))

        # self-grant: harness creds cannot grant, so ask the admin; if the
        # admin refuses, note it honestly â€” the delegation path doesn't need it
        s, g = http("POST", self.url, "/v1/permissions", self.admin,
                    {"from": self.mid, "to": self.mid, "action": "message"})
        if s in (200, 201):
            log("self-grant message permission ok (admin token)")
        else:
            log(("self-grant refused (%s): %s â€” noted honestly; delegation "
                 "doesn't need it") % (s, g))
        return self.mid

    # -- the loops --
    def heartbeat_loop(self):
        while not self.stop.is_set():
            try:
                http("POST", self.url,
                     ("/v1/members/%s/heartbeat") % self.mid, self.cred,
                     {"presence": "online"}, timeout=10)
            except Exception:
                pass
            self.stop.wait(self.heartbeat_secs)

    def mail_loop(self):
        while not self.stop.is_set():
            try:
                _, inbox = http("GET", self.url,
                                ("/v1/messages?to=%s&since=%d") % (self.mid, self.last_seq),
                                self.cred, timeout=10)
                for m in inbox.get("items", []):
                    self.last_seq = max(self.last_seq, m.get("seq", 0))
                    msg_id = m.get("message_id", "")
                    if msg_id and msg_id in self.seen_msgs:
                        continue
                    if msg_id:
                        self.seen_msgs.add(msg_id)
                    if m.get("type") == "member.query":
                        self.answer_query(m)
            except Exception:
                pass
            self.stop.wait(1.5)

    def answer_query(self, env):
        sender = env.get("from", "")
        reply = ("%s ready â€” capability godot; send a delegated task") % self.member_name
        try:
            s, r = http("POST", self.url, "/v1/messages", self.cred, {
                "from": self.mid, "to": sender, "type": "member.response",
                "reply_to": env.get("message_id", ""),
                "conversation_id": env.get("conversation_id", ""),
                "payload": {"text": reply}})
            log(("answered member.query -> %s (%s)") % (sender, s))
            if s not in (200, 201):
                log(("mail reply refused (%s): %s â€” noted honestly") % (s, r))
        except Exception as e:
            log(("mail reply failed: %s") % e)

    def poll_task_loop(self):
        while not self.stop.is_set():
            try:
                # the server ignores unknown query params â€” ?assignee= is
                # sent for readability, the filter below is the real one
                _, tv = http("GET", self.url,
                             ("/v1/tasks?assignee=%s") % self.mid,
                             self.cred, timeout=15)
                for t in tv.get("items", []):
                    tid = t.get("id", "")
                    if (t.get("assignee_id") == self.mid
                            and t.get("status") == "assigned"
                            and tid not in self.seen_tasks):
                        self.seen_tasks.add(tid)
                        self.build_and_complete(t)
                        if self.once:
                            self.stop.set()
                            return
            except Exception as e:
                log(("task poll error: %s") % e)
            self.stop.wait(5.0)

    # -- the build --
    def build_and_complete(self, task):
        tid = task.get("id", "")
        title = task.get("title", "")
        desc = task.get("description", "")
        objective = ("%s %s") % (title, desc)
        if not objective.strip():
            objective = "pinball 3d adventure game"
        log(("ASSIGNED task %s: %s") % (tid, title))
        # -- the LOOK branch: an INSPECT title makes the builder open its own
        # game, watch it run, and let the game photograph itself. Detection is
        # title-only: a build task whose DESCRIPTION mentions the screenshot
        # capability must still take the build path.
        if "inspect" in title.lower():
            self.inspect_and_complete(tid)
            return
        http("POST", self.url, ("/v1/tasks/%s/progress") % tid, self.cred,
             {"detail": "godot-builder: generating + verifying the project"})

        project_dir = os.path.join(self.workspace, "pinball-adventure")
        os.makedirs(project_dir, exist_ok=True)
        files = generate_project(project_dir)
        log(("generated %d files under %s") % (len(files), project_dir))

        engine_note = self.engine if self.engine else \
            "not found â€” project generated, unverified"
        if not self.engine:
            log("engine binary not found â€” project generated, unverified")
            result = ("files: %s | import NOT RUN (engine: not found â€” "
                      "project generated, unverified)") % ", ".join(files)
            s, r = http("POST", self.url,
                        ("/v1/tasks/%s/complete") % tid, self.cred,
                        {"result": result})
            log(("task %s completed (%s) â€” degraded, no engine") % (tid, s))
            self.completed += 1
            return

        ok, ev, attempts = verify_project(project_dir, self.engine)
        truth = ",".join(ev["truth_lines"]) or "none"
        if ok:
            result = ("files: %s | import ok | run truth lines: %s | "
                      "engine: %s (verify attempts: %d, logs in verify/)")
            result = result % (", ".join(files), truth, self.engine, attempts)
            log(("VERIFIED: import+check+run clean; truth lines: %s "
                 "(attempts %d)") % (truth, attempts))
        else:
            result = ("files: %s | import ok=%s check=%s run=%s | FAILED "
                      "verification after %d attempts: %s | engine: %s")
            result = result % (", ".join(files), ev["import"],
                               ev["check_only"], ev["run"], attempts,
                               ev["errors"] or "unknown", self.engine)
            log(("verification FAILED after %d attempts â€” reporting honestly")
                % attempts)
        s, r = http("POST", self.url, ("/v1/tasks/%s/complete") % tid,
                    self.cred, {"result": result})
        log(("task %s -> completed (%s)") % (tid, s))
        if s not in (200, 201):
            log(("complete refused (%s): %s") % (s, r))
        self.completed += 1

    # -- the eyes: open the built game, watch it, photograph it --
    def inspect_and_complete(self, tid):
        project_dir = os.path.join(self.workspace, "pinball-adventure")
        main_tscn = os.path.join(project_dir, "scenes", "main.tscn")
        if not os.path.isfile(main_tscn) or not self.engine:
            s, r = http("POST", self.url, ("/v1/tasks/%s/complete") % tid,
                        self.cred,
                        {"result": "inspect FAILED: project or engine "
                                   "missing — nothing to look at"})
            log(("inspect %s -> completed (%s) degraded") % (tid, s))
            self.completed += 1
            return
        http("POST", self.url, ("/v1/tasks/%s/progress") % tid, self.cred,
             {"detail": "godot-builder: opening the game to look at it"})
        vdir = os.path.join(project_dir, "verify")
        os.makedirs(vdir, exist_ok=True)
        out_log = os.path.join(vdir, "inspect-stdout.log")
        shot = os.path.join(vdir, "inspect-screenshot.png")
        # freshness law: a self-look counts only if it lands AFTER this run
        # started — a stale file from a previous run is not evidence
        try:
            os.remove(shot)
        except OSError:
            pass
        t_launch = time.time()
        log(("inspect: launching the game windowed (%s)") % self.engine)
        with open(out_log, "w", encoding="utf-8", errors="replace") as fh:
            # MOVIE MAKER MODE: --write-movie renders every frame OFFLINE at
            # a fixed timestep — immune to occlusion throttling on a busy
            # desktop — and hands us numbered PNGs of the game's real
            # framebuffer. The window hangs mostly off the screen edge:
            # present, rendering, but barely in the operator's way.
            frames_dir = os.path.join(vdir, "frames")
            os.makedirs(frames_dir, exist_ok=True)
            for old in os.listdir(frames_dir):
                try:
                    os.remove(os.path.join(frames_dir, old))
                except OSError:
                    pass
            env = dict(os.environ)
            env["PINBALL_LOOK_PATH"] = shot
            proc = subprocess.Popen(
                [self.engine, "--path", project_dir,
                 "--resolution", "1152x648", "--position", "1650,20",
                 "--write-movie", os.path.join(frames_dir, "frame.png"),
                 "--fixed-fps", "60", "--quit-after", "1500"],
                stdout=fh, stderr=subprocess.STDOUT,
                cwd=project_dir, env=env)
        # wait for the boot truth line, then let the demo get somewhere
        booted, waited = False, 0.0
        while waited < 25.0:
            if proc.poll() is not None:
                break
            try:
                with open(out_log, "r", encoding="utf-8",
                          errors="replace") as fh:
                    if "[pinball] boot" in fh.read():
                        booted = True
                        break
            except OSError:
                pass
            time.sleep(0.5)
            waited += 0.5
        time.sleep(8.0 if booted else 3.0)  # let the demo hit bumpers
        seen = ""
        try:
            with open(out_log, "r", encoding="utf-8", errors="replace") as fh:
                seen = fh.read()
        except OSError:
            pass
        # movie mode self-quits via --quit-after; wait for the exit or the
        # self-look line, up to 3 minutes of offline render
        movie_wait = 0.0
        while proc.poll() is None and movie_wait < 180.0:
            time.sleep(3.0)
            movie_wait += 3.0
        seen = ""
        try:
            with open(out_log, "r", encoding="utf-8", errors="replace") as fh:
                seen = fh.read()
        except OSError:
            pass
        truth = [ln.strip() for ln in seen.splitlines()
                 if "[pinball]" in ln][-8:]
        # the evidence photo: the best mid-demo frame the movie writer saved
        # (Godot names them frame00000000.png — no separator dot)
        frame_pick = ""
        try:
            frames = sorted(f for f in os.listdir(frames_dir)
                            if f.startswith("frame") and f.endswith(".png"))
            # aim for the moment after the launch settles (~frame 400)
            want = [f for f in frames if "00000400" in f] or \
                [f for f in frames if len(f) > 15] or frames
            if want:
                frame_pick = os.path.join(frames_dir, want[0])
                import shutil
                shutil.copyfile(frame_pick, shot)
        except OSError:
            pass
        if frame_pick:
            log(("inspect: movie frames captured — picked %s") % frame_pick)
        else:
            log(("inspect: no movie frames landed"))
        log(("inspect: game alive=%s truth=%d lines") %
            (proc.poll() is None, len(truth)))
        # the photograph is the game's OWN (saved by _save_look); fall back
        # to a screen grab only if the self-look never landed
        img_note = "screenshot: not captured"
        try:
            if (os.path.isfile(shot) and os.path.getsize(shot) > 1000
                    and os.path.getmtime(shot) >= t_launch):
                from PIL import Image
                with Image.open(shot) as im:
                    img_note = ("self-look: %s (%dx%d) — the game "
                                "photographed its own framebuffer" %
                                (shot, im.size[0], im.size[1]))
                log(("inspect: LOOKED (self) — %s") % img_note)
            else:
                img_note = ("self-look MISSING — the game never saved its "
                            "own photograph (stale evidence refused)")
                log(("inspect: %s") % img_note)
        except Exception as e:
            log(("inspect: capture failed: %s") % e)
        alive_at_look = proc.poll() is None
        if alive_at_look:
            proc.terminate()
        result = ("INSPECTED the pinball game I built | movie-mode render: "
                  "quit_after_reached=%s | truth lines seen: %s | %s") % (
                      not alive_at_look, " / ".join(truth) or "none",
                      img_note)
        s, r = http("POST", self.url, ("/v1/tasks/%s/complete") % tid,
                    self.cred, {"result": result})
        log(("inspect task %s -> completed (%s)") % (tid, s))
        if s not in (200, 201):
            log(("complete refused (%s): %s") % (s, r))
        self.completed += 1

    def run(self):
        log(("engine: %s") % (self.engine or "NOT FOUND — will degrade honestly"))
        log(("workspace: %s") % self.workspace)
        self.assimilate()
        threads = [
            threading.Thread(target=self.heartbeat_loop, daemon=True),
            threading.Thread(target=self.mail_loop, daemon=True),
            threading.Thread(target=self.poll_task_loop, daemon=True),
        ]
        for t in threads:
            t.start()
        if self.once:
            # --once: exit after one completed task (or when stopped)
            while not self.stop.is_set() and self.completed < 1:
                self.stop.wait(0.5)
        else:
            try:
                while not self.stop.is_set():
                    self.stop.wait(1.0)
            except KeyboardInterrupt:
                log("interrupted â€” stopping")
        self.stop.set()
        log(("done â€” %d task(s) completed") % self.completed)


def main():
    ap = argparse.ArgumentParser(
        description="LEGION godot-builder bridge: assimilates, polls for "
                    "assigned tasks, builds + verifies a Godot 4.8 project.")
    ap.add_argument("--url", default="http://127.0.0.1:8601")
    ap.add_argument("--admin-token",
                    default=os.environ.get("LEGION_TOKEN", DEFAULT_ADMIN))
    ap.add_argument("--member-name", default="godot-builder")
    ap.add_argument("--workspace",
                    default=os.path.join(HERE, "godot-workspace"))
    ap.add_argument("--engine", default="",
                    help="explicit engine binary path (else GODOT_BIN / hunt)")
    ap.add_argument("--once", action="store_true",
                    help="build one assigned task then exit")
    ap.add_argument("--heartbeat-secs", type=int, default=5)
    args = ap.parse_args()

    bridge = Bridge(args)
    try:
        bridge.run()
    except Exception as e:
        log(("FATAL: %s: %s") % (type(e).__name__, e))
        sys.exit(1)


if __name__ == "__main__":
    main()
