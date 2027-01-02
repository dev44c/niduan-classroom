"""Community Edition core verification tests (no license file required)."""
from __future__ import annotations

import hashlib
import os
import tempfile
import unittest
from pathlib import Path

import community_wire
import frame_codec


class TestCommunityWireCrypto(unittest.TestCase):
    def test_derive_comm_secret_vector(self) -> None:
        # Must match the precompiled Windows C++20 community wire crypto vector
        expected = "ce:v1:" + hashlib.sha256(b"open-classroom-ce-v1:test-secret").hexdigest()
        self.assertEqual(community_wire.derive_community_comm_secret("test-secret"), expected)

    def test_handshake_and_channels_roundtrip(self) -> None:
        secret = "lab-secret-123"
        comm_secret = community_wire.derive_community_comm_secret(secret)
        challenge = community_wire.generate_challenge()

        resp = community_wire.sign_challenge(challenge, comm_secret, secret)
        self.assertTrue(community_wire.verify_challenge_response(challenge, resp, comm_secret, secret))
        self.assertFalse(community_wire.verify_challenge_response(challenge, resp, comm_secret, "wrong"))

        proof = community_wire.make_server_proof(challenge, "nonce-1", comm_secret, secret)
        self.assertTrue(community_wire.verify_server_proof(proof, challenge, "nonce-1", comm_secret, secret))
        self.assertFalse(community_wire.verify_server_proof(proof, challenge, "nonce-2", comm_secret, secret))

        server_sess = community_wire.create_session(comm_secret, challenge)
        client_sess = community_wire.create_session(comm_secret, challenge)
        self.assertEqual(server_sess.session_key, client_sess.session_key)

        env = community_wire.wrap_message(server_sess, '{"type":"heartbeat"}')
        self.assertEqual(community_wire.unwrap_message(client_sess, env), '{"type":"heartbeat"}')
        with self.assertRaises(community_wire.MessageIntegrityError):
            community_wire.unwrap_message(client_sess, env)  # replay rejected

        sealed = community_wire.seal_command(
            server_sess, "classroom", "lock", {"message": "focus"}, request_id="req-1"
        )
        opened = community_wire.open_command(client_sess, sealed)
        self.assertEqual(opened["module"], "classroom")
        self.assertEqual(opened["action"], "lock")
        self.assertEqual(opened["data"], {"message": "focus"})
        self.assertEqual(opened["request_id"], "req-1")

        resp_bytes = community_wire.seal_response(client_sess, {"ok": True, "value": 42})
        resp_obj = community_wire.open_response(server_sess, resp_bytes)
        self.assertEqual(resp_obj, {"ok": True, "value": 42})

        enc_frame = frame_codec.seal_enc_frame(server_sess.session_key, {"type": "broadcast_frame", "seq": 1}, b"payload")
        hdr, payload = frame_codec.open_enc_frame(client_sess.session_key, enc_frame)
        self.assertEqual(hdr["seq"], 1)
        self.assertEqual(payload, b"payload")


class TestCommunityServerNoLicenseBoot(unittest.TestCase):
    def test_lifespan_boots_without_license_file(self) -> None:
        from fastapi.testclient import TestClient

        from server import config as server_config

        with tempfile.TemporaryDirectory(prefix="classroom_ce_test_", ignore_cleanup_errors=True) as tmp:
            cfg_path = Path(tmp) / "server_config.yaml"
            data_dir = Path(tmp) / "data"
            data_dir.mkdir(parents=True, exist_ok=True)
            cfg_path.write_text(
                "\n".join([
                    "server:",
                    "  host: 127.0.0.1",
                    "  port: 18080",
                    "  secret_key: ce-test-secret",
                    "deployment:",
                    "  mode: remote",
                    "auth:",
                    "  jwt_secret: ce-test-jwt-secret-0123456789",
                    "  admin_username: admin",
                    "  admin_password: ChangeMe123!",
                    "  force_password_change_on_default: false",
                    "startup:",
                    "  strict: false",
                    "  check_port_conflict: false",
                    f"data_dir: {data_dir.as_posix()!r}",
                ]) + "\n",
                encoding="utf-8",
            )

            old_cfg_path = server_config.CONFIG_PATH
            server_config.CONFIG_PATH = cfg_path
            server_config._config = None
            server_config.reset_data_dir_cache()
            server_config.reload_config()
            try:
                from server.app import app

                with TestClient(app) as client:
                    r_info = client.get("/api/info")
                    self.assertEqual(r_info.status_code, 200)

                    r_login = client.post(
                        "/api/auth/login",
                        json={"username": "admin", "password": "ChangeMe123!"},
                    )
                    self.assertEqual(r_login.status_code, 200, r_login.text)
                    login_data = r_login.json()
                    token = login_data.get("access_token") or login_data.get("token")
                    self.assertTrue(token, login_data)
                    headers = {"Authorization": f"Bearer {token}"}

                    r_me = client.get("/api/auth/me", headers=headers)
                    self.assertEqual(r_me.status_code, 200, r_me.text)
                    me = r_me.json()
                    self.assertEqual(me["role"], "admin")
                    self.assertIn("netguard", me.get("features", []))
                    self.assertIn("whiteboard", me.get("features", []))

                    r_lic = client.get("/api/system/license", headers=headers)
                    self.assertEqual(r_lic.status_code, 200, r_lic.text)
                    self.assertEqual(r_lic.json().get("edition"), "community")

                    for path in (
                        "/api/devices",
                        "/api/groups",
                        "/api/students",
                        "/api/netguard/settings",
                        "/api/netguard/rules",
                        "/api/classroom/app-policy",
                        "/api/files/intercept/rules",
                        "/api/whiteboards",
                        "/api/backup/domains",
                        "/api/backup/list",
                        "/api/announce",
                        "/api/audit/logs",
                        "/api/sync-providers",
                        "/api/bookmarks",
                        "/api/class-session/active",
                        "/api/class-session/list",
                        "/api/system/server-info",
                        "/api/system/remote-desktop/turn/detect",
                        "/api/remote-desktop/ice-servers",
                        "/api/devices/screenwatch/cached-frames?device_ids=DEV-CE-1",
                    ):
                        r = client.get(path, headers=headers)
                        self.assertEqual(r.status_code, 200, f"{path} -> {r.status_code} {r.text}")

                    # TURN setup/detect endpoints must reject unauthenticated requests
                    r_turn_unauth = client.get("/api/system/remote-desktop/turn/detect")
                    self.assertEqual(r_turn_unauth.status_code, 401, r_turn_unauth.text)

                    # TURN test accepts empty list cleanly
                    r_turn_test = client.post(
                        "/api/system/remote-desktop/turn/test",
                        json={"ice_servers": []},
                        headers=headers,
                    )
                    self.assertEqual(r_turn_test.status_code, 200, r_turn_test.text)
                    self.assertTrue(r_turn_test.json().get("ok"), r_turn_test.text)

                    # Commercial schedule routes must not exist in CE
                    registered_paths = {getattr(rt, "path", "") for rt in app.routes}
                    self.assertFalse(
                        any(p.startswith("/api/class-session/schedule") for p in registered_paths),
                        [p for p in registered_paths if "schedule" in p],
                    )
                    r_sched = client.post("/api/class-session/schedule", json={}, headers=headers)
                    self.assertIn(r_sched.status_code, (404, 405), r_sched.text)

                    # Screen broadcast routes enforce authentication & must_change_password
                    r_sb_unauth = client.post("/api/screenbroadcast/start", json={})
                    self.assertEqual(r_sb_unauth.status_code, 401, r_sb_unauth.text)

                    from server.db import crud as db_crud

                    # Avatar helper must not query dropped commercial tables
                    self.assertEqual(db_crud.get_student_avatar_file_id_map(["S001", "S002"]), {})

                    # Student CRUD + password + rename + delete on freshly migrated CE DB
                    db_crud.upsert_student(student_id="S001", name="Alice", class_name="ClassA")
                    self.assertTrue(db_crud.set_student_password(student_id="S001", password="pass1234"))
                    self.assertTrue(db_crud.verify_student_password("S001", "pass1234"))
                    self.assertFalse(db_crud.verify_student_password("S001", "wrong"))
                    self.assertTrue(db_crud.rename_student_id(old_student_id="S001", new_student_id="S002"))
                    self.assertTrue(db_crud.delete_student(student_id="S002"))

                    # Class session + checkin evidence (migrations v46 + v117 + v118)
                    db_crud.create_device(device_id="DEV-CE-1", name="LabPC-01", ip="127.0.0.1")
                    db_crud.upsert_student(student_id="S100", name="Bob", class_name="ClassA")
                    sess = db_crud.create_class_session(
                        title="CS101",
                        class_name="ClassA",
                        created_by="admin",
                        created_by_user_id=1,
                        target_device_ids=["DEV-CE-1"],
                        expires_in_sec=3600,
                    )
                    sess_id = sess["session"]["id"]
                    self.assertGreater(sess_id, 0)
                    bind_res = db_crud.teacher_assign_checkin(
                        session_id=sess_id,
                        student_id="S100",
                        device_id="DEV-CE-1",
                        actor="admin",
                    )
                    self.assertTrue(bind_res.get("ok"), bind_res)

                    # Force must_change_password and verify screenbroadcast rejects with 403
                    db_crud.set_user_must_change_password("admin", True)
                    r_login2 = client.post(
                        "/api/auth/login",
                        json={"username": "admin", "password": "ChangeMe123!"},
                    )
                    self.assertEqual(r_login2.status_code, 200, r_login2.text)
                    tok2 = r_login2.json().get("access_token") or r_login2.json().get("token")
                    h2 = {"Authorization": f"Bearer {tok2}"}
                    r_sb_pwd = client.post("/api/screenbroadcast/start", json={}, headers=h2)
                    self.assertEqual(r_sb_pwd.status_code, 403, r_sb_pwd.text)
                    r_webrtc_pwd = client.get("/api/screenbroadcast/webrtc/status", headers=h2)
                    self.assertEqual(r_webrtc_pwd.status_code, 403, r_webrtc_pwd.text)
                    r_turn_pwd = client.get("/api/system/remote-desktop/turn/detect", headers=h2)
                    self.assertEqual(r_turn_pwd.status_code, 403, r_turn_pwd.text)
            finally:
                server_config.CONFIG_PATH = old_cfg_path
                server_config._config = None
                server_config.reset_data_dir_cache()


class TestCommunityFeatureGuardFailClosed(unittest.TestCase):
    def test_server_and_client_guards_fail_closed_for_commercial_modules(self) -> None:
        from server import license_guard as srv_guard
        from client import license_guard as cli_guard

        for mod, act in (
            ("ai", "chat"),
            ("points_shop", "sync"),
            ("pets", "feed"),
            ("exam", "start"),
            ("winpe", "deploy"),
            ("classroom", "unknown_commercial_action"),
            ("", ""),
        ):
            self.assertFalse(srv_guard.is_command_allowed(mod, act), f"server allowed {mod}.{act}")
            with self.assertRaises(srv_guard.FeatureBlocked):
                srv_guard.assert_command_allowed(mod, act)
            self.assertFalse(cli_guard.is_allowed(mod, act), f"client allowed {mod}.{act}")

        for mod, act in (
            ("classroom", "lock_screen"),
            ("classroom", "push"),
            ("classroom", "random_pick_start"),
            ("classroom", "byod_rollcall_start"),
            ("classroom", "number_bomb_start"),
            ("classroom", "class_checkin_start"),
            ("netguard", "sync_rules"),
            ("announce", "board_sync"),
            ("filetransfer", "download"),
            ("p2p_relay", "serve"),
            ("screenbroadcast", "start"),
            ("system", "heartbeat"),
        ):
            self.assertTrue(srv_guard.is_command_allowed(mod, act), f"server blocked {mod}.{act}")
            self.assertTrue(cli_guard.is_allowed(mod, act), f"client blocked {mod}.{act}")

    def test_windows_server_installer_requires_no_license(self) -> None:
        import inspect
        from tools.server_windows import deployment, install

        self.assertNotIn("license_file", inspect.signature(install.deploy).parameters)
        self.assertNotIn("license.lic", deployment.PROTECTED)


if __name__ == "__main__":
    unittest.main()
