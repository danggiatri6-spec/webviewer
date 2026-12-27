"""Unit tests for Stage 8: AvatarAnimation (Low 20) & AvatarAppearance (Low 158) baked textures."""
from __future__ import annotations

import unittest

from gateway.sl_region import (
    MSG_AVATAR_ANIMATION,
    MSG_AVATAR_APPEARANCE,
    WireWriter,
    build_packet,
    parse_packet,
)
from gateway.sl_world import (
    PCODE_AVATAR,
    SlWorldState,
    infer_avatar_pose,
    parse_avatar_animation,
    parse_avatar_appearance,
)

AVATAR_ID = "11111111-2222-3333-4444-555555555555"
WALK_ANIM = "6ed24bd8-91aa-4b12-ccc7-c97c857ab4e0"
SIT_ANIM = "1a5fe8ac-a804-8a5d-7cbd-56bd83184568"
TYPING_ANIM = "c541c47f-e0c0-058b-ad1a-d6ae3a4584d9"
DEFAULT_TEX = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
UPPER_BAKED_TEX = "99999999-8888-7777-6666-555555555555"
HEAD_BAKED_TEX = "77777777-6666-5555-4444-333333333333"


class TestAvatarAnimAndAppearance(unittest.TestCase):
    def test_avatar_animation_decode_and_pose_priority(self):
        # Multiple concurrent animations: typing + walk -> walk wins
        body = (
            WireWriter()
            .uuid(AVATAR_ID)
            .u8(2)
            .uuid(TYPING_ANIM).s32(1)
            .uuid(WALK_ANIM).s32(2)
            .bytes()
        )
        pkt = build_packet(12, MSG_AVATAR_ANIMATION, body, reliable=True)
        parsed = parse_packet(pkt)
        self.assertEqual(parsed["name"], "AvatarAnimation")
        info = parse_avatar_animation(parsed["payload"])
        self.assertEqual(info["agent_id"], AVATAR_ID)
        self.assertEqual(info["pose"], "walk")
        self.assertEqual(len(info["animations"]), 2)

        # Sit overrides walk and typing
        self.assertEqual(infer_avatar_pose([TYPING_ANIM, WALK_ANIM, SIT_ANIM]), "sit")
        self.assertEqual(infer_avatar_pose([]), "stand")

    def test_avatar_appearance_baked_textures_and_height(self):
        # Build TextureEntry: default texture + face 8 (head) + face 9 (upper) + terminator + RGBA
        te = (
            WireWriter()
            .uuid(DEFAULT_TEX)
            # Face 8 bitfield = 1<<8 = 256 -> varint: (256>>7)|0x80 = 0x82, 256&0x7F = 0x00
            .u8(0x82).u8(0x00).uuid(HEAD_BAKED_TEX)
            # Face 9 bitfield = 1<<9 = 512 -> varint: (512>>7)|0x80 = 0x84, 512&0x7F = 0x00
            .u8(0x84).u8(0x00).uuid(UPPER_BAKED_TEX)
            .u8(0x00)  # end of texture overrides
            .u8(0).u8(0).u8(0).u8(0)  # inverted RGBA -> (1, 1, 1, 1)
            .bytes()
        )
        # VisualParams with 35 entries, index 33 = 128 (~1.85m)
        vp = bytes([128] * 35)
        body = (
            WireWriter()
            .uuid(AVATAR_ID)
            .u8(0)  # IsTrial
            .var2(te)
            .u8(len(vp))
            .raw(vp)
            .bytes()
        )
        pkt = build_packet(13, MSG_AVATAR_APPEARANCE, body, reliable=True)
        parsed = parse_packet(pkt)
        self.assertEqual(parsed["name"], "AvatarAppearance")
        info = parse_avatar_appearance(parsed["payload"])
        self.assertEqual(info["agent_id"], AVATAR_ID)
        self.assertEqual(info["head_tex_id"], HEAD_BAKED_TEX)
        self.assertEqual(info["upper_tex_id"], UPPER_BAKED_TEX)
        self.assertEqual(info["lower_tex_id"], DEFAULT_TEX)
        self.assertAlmostEqual(info["height_m"], 1.85, places=2)

    def test_world_state_snapshot_includes_pose_and_appearance(self):
        ws = SlWorldState()
        ws.apply_object_updates({
            "objects": [{
                "local_id": 701,
                "full_id": AVATAR_ID,
                "pcode": PCODE_AVATAR,
                "position": (128.0, 130.0, 25.0),
                "scale": (0.45, 0.6, 1.8),
                "rotation": (0.0, 0.0, 0.0, 1.0),
                "parent_id": 0,
                "name": "Alice Resident",
            }],
        })
        ws.apply_avatar_animation({"agent_id": AVATAR_ID, "animations": [SIT_ANIM], "pose": "sit"})
        ws.apply_avatar_appearance({
            "agent_id": AVATAR_ID,
            "head_tex_id": HEAD_BAKED_TEX,
            "upper_tex_id": UPPER_BAKED_TEX,
            "lower_tex_id": DEFAULT_TEX,
            "height_m": 1.85,
        })
        snap = ws.snapshot((128.0, 128.0, 25.0))
        self.assertEqual(len(snap["objects"]), 1)
        av = snap["objects"][0]
        self.assertTrue(av["isAvatar"])
        self.assertEqual(av["pose"], "sit")
        self.assertEqual(av["appearance"]["upperTexId"], UPPER_BAKED_TEX)
        self.assertEqual(av["appearance"]["headTexId"], HEAD_BAKED_TEX)


if __name__ == "__main__":
    unittest.main()
