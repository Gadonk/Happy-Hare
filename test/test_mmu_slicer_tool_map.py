# Happy Hare slicer tool map tests: MMU_SLICER_TOOL_MAP argument checking and the
# slicer/gate count sanity check in MMU_START_SETUP (whose body runs for real here).
#
#   ./venv/bin/python -m unittest test.test_mmu_slicer_tool_map
#
# This file may be distributed under the terms of the GNU GPLv3 license.

import logging
import unittest

from test.hh import session

logging.getLogger().setLevel(logging.CRITICAL)


class SlicerToolMapTestCase(unittest.TestCase):

    def setUp(self):
        self.hh = session('boxturtle')
        self.hh.boot()
        self.assertEqual(self.hh.errors, [], 'bootup was not clean')
        self.hh.printer.harness_macro_effects['MMU_START_SETUP'] = (
            lambda macro, gcmd: macro.run_body(gcmd))
        sw_vars = self.hh.printer.lookup_object('gcode_macro _MMU_SOFTWARE_VARS')
        sw_vars.variables = dict(sw_vars.variables, home_mmu=False, automap_strategy='none')

    def tearDown(self):
        self.hh.close()

    def test_purge_volumes_count_error_reports_slicer_tool_counts(self):
        # 3 slicer tools on 4 gates accepts 1, 3, 6 or 9 values
        with self.assertRaises(self.hh.gcode.error) as cm:
            self.hh.run_gcode('MMU_SLICER_TOOL_MAP NUM_SLICER_TOOLS=3 PURGE_VOLUMES=1,2,3,4,5')
        self.assertIn('Expected 1, 3, 6, or 9, got 5', str(cm.exception))

    def start_setup(self, num_tools):
        tools = range(num_tools)
        self.hh.run_gcode(
            'MMU_START_SETUP INITIAL_TOOL=0 REFERENCED_TOOLS=0 PURGE_VOLUMES=0'
            ' TOOL_COLORS=%s TOOL_TEMPS=%s TOOL_MATERIALS=%s FILAMENT_NAMES=%s' % (
                ','.join('ff0000' for _ in tools), ','.join('210' for _ in tools),
                ','.join('PLA' for _ in tools), ','.join('n%d' % t for t in tools)))

    def test_more_slicer_tools_than_gates_fails_clearly(self):
        with self.assertRaises(self.hh.printer.command_error) as cm:
            self.start_setup(5)
        self.assertIn('5 extruders but your MMU only has 4 gates', str(cm.exception))

    def test_fewer_slicer_tools_than_gates_warns_and_continues(self):
        self.start_setup(3)
        self.assertTrue(any('setup with 3 extruders but your MMU has 4 gates! These should match'
                            ' but will attempt to continue' in m.replace('\xa0', ' ')
                            for m in self.hh.console),
                        self.hh.console)
        self.assertEqual(self.hh.mmu.gate_maps.slicer_tool_map['tools']['2']['material'], 'PLA')

    def test_a_whole_map_follows_through_as_a_single_remap_does(self):
        mmu, maps = self.hh.mmu, self.hh.mmu.gate_maps
        maps.slicer_tool_map['tools']['1'] = dict(color='ff0000')
        self.assertEqual((mmu.gate_selected, mmu.tool_selected), (0, 0))
        self.hh.run_gcode('MMU_TTG_MAP MAP=1,0,2,3 QUIET=1')
        # The slicer's color for T1 is on the gate T1 now feeds, and the selected tool is the one mapped to the gate
        self.assertEqual(maps.slicer_color_rgb[0], (1., 0., 0.))
        self.assertEqual(mmu.tool_selected, 1)

class SpoolIdAutomapTestCase(unittest.TestCase):

    def setUp(self):
        self.hh = session('boxturtle')
        self.addCleanup(self.hh.close)
        self.hh.boot()
        self.hh.printer.harness_macro_effects['MMU_START_SETUP'] = (
            lambda macro, gcmd: macro.run_body(gcmd))
        sw_vars = self.hh.printer.lookup_object('gcode_macro _MMU_SOFTWARE_VARS')
        sw_vars.variables = dict(sw_vars.variables, home_mmu=False, automap_strategy='spool_id')
        self.maps = self.hh.mmu.gate_maps
        for gate, spool_id in enumerate((3, 55)):
            self.hh.place_filament(gate)
            self.hh.run_gcode('MMU_GATE_MAP GATE=%d SPOOLID=%d AVAILABLE=1 COLOR=000000 MATERIAL=PLA QUIET=1'
                              % (gate, spool_id))
        self.assertEqual(self.maps.gate_spool_id, [3, 55, -1, -1])
        self.assertEqual(self.hh.errors, [])

    def setup_print(self, extra):
        self.hh.run_gcode(
            'MMU_START_SETUP INITIAL_TOOL=2 REFERENCED_TOOLS=0 PURGE_VOLUMES=0'
            ' TOOL_COLORS=000000,000000,000000 TOOL_TEMPS=210,210,210 TOOL_MATERIALS=PLA,PLA,PLA ' + extra)

    def test_explicit_ids_follow_tool_numbers_including_unused_slots(self):
        self.setup_print('FILAMENT_NAMES=black,unused,black SPOOL_IDS=55,,3')
        self.assertEqual(self.maps.ttg_map, [1, 1, 0, 3])
        self.assertEqual(self.maps.slicer_tool_map['tools']['2']['spool_id'], 3)
        self.assertEqual(self.maps.gate_spool_id, [3, 55, -1, -1])
        self.assertEqual(self.hh.errors, [])

    def test_profile_marker_preserves_name_and_leading_zeroes(self):
        self.setup_print('FILAMENT_NAMES="(#55) Black,unused,PLA 1.75 (#003)"')
        self.assertEqual(self.maps.ttg_map, [1, 1, 0, 3])
        self.assertEqual(self.maps.slicer_tool_map['tools']['2']['name'], 'PLA 1.75 (#003)')

    def test_explicit_ids_override_profile_markers(self):
        self.setup_print('FILAMENT_NAMES="(#3) Black,unused,(#55) Black" SPOOL_IDS=55,,3')
        self.assertEqual(self.maps.ttg_map, [1, 1, 0, 3])

    def test_unmatched_second_spool_does_not_remap_first_tool(self):
        with self.assertRaisesRegex(self.hh.gcode.error, 'T2.*99'):
            self.setup_print('FILAMENT_NAMES=black,unused,black SPOOL_IDS=55,,99')
        self.assertEqual(self.maps.ttg_map, [0, 1, 2, 3])

    def test_wrong_list_length_fails_before_mapping(self):
        with self.assertRaisesRegex(self.hh.gcode.error, 'SPOOL_IDS'):
            self.setup_print('FILAMENT_NAMES=black,unused,black SPOOL_IDS=55,3')
        self.assertEqual(self.maps.ttg_map, [0, 1, 2, 3])

    def test_direct_command_uses_the_physical_spool_only(self):
        self.hh.run_gcode('MMU_SLICER_TOOL_MAP TOOL=0 SPOOLID=55 AUTOMAP=spool_id')
        self.assertEqual(self.maps.ttg_map[0], 1)
        self.assertEqual(self.hh.errors, [])

    def test_empty_gate_with_stale_id_stays_empty(self):
        self.maps.gate_status[1] = 0
        with self.assertRaisesRegex(self.hh.gcode.error, 'gate 1 is empty'):
            self.hh.run_gcode('MMU_SLICER_TOOL_MAP TOOL=0 SPOOLID=55 AUTOMAP=spool_id')
        self.assertEqual(self.maps.ttg_map[0], 0)
        self.assertEqual(self.maps.gate_status[1], 0)

    def test_missing_tool_data_cannot_leave_a_stale_mapping(self):
        with self.assertRaisesRegex(self.hh.printer.command_error, 'T2'):
            self.hh.run_gcode('MMU_START_SETUP INITIAL_TOOL=0 REFERENCED_TOOLS=0,2 TOOL_COLORS=000000 SPOOL_IDS=55')
        with self.assertRaisesRegex(self.hh.printer.command_error, 'filament name'):
            self.setup_print('FILAMENT_NAMES="(#55),extra,unused,(#3)"')
        self.assertEqual(self.maps.ttg_map, [0, 1, 2, 3])

    def test_wrong_parameter_does_not_fall_back_to_name(self):
        with self.assertRaisesRegex(self.hh.gcode.error, 'SPOOLID'):
            self.hh.run_gcode("MMU_SLICER_TOOL_MAP TOOL=0 SPOOL_IDS=3 NAME='(#55)' AUTOMAP=spool_id")
        self.assertEqual(self.maps.ttg_map[0], 0)

    def test_invalid_or_ambiguous_input_never_falls_back_to_color(self):
        for params in ('SPOOLID=-1', 'SPOOLID=0', 'SPOOLID=55x', "NAME='PLA 55'", "NAME='(#3) (#55)'"):
            with self.subTest(params=params), self.assertRaises(self.hh.gcode.error):
                self.hh.run_gcode('MMU_SLICER_TOOL_MAP TOOL=2 COLOR=000000 AUTOMAP=spool_id ' + params)
            self.assertEqual(self.maps.ttg_map[2], 2)

    def test_duplicate_assignment_is_an_error(self):
        self.maps.gate_spool_id[0] = 55
        with self.assertRaisesRegex(self.hh.gcode.error, '55'):
            self.hh.run_gcode('MMU_SLICER_TOOL_MAP TOOL=2 SPOOLID=55 AUTOMAP=spool_id')
        self.assertEqual(self.maps.ttg_map[2], 2)

    def test_skip_automap_and_unused_tools_do_not_require_ids(self):
        self.hh.run_gcode('MMU_SLICER_TOOL_MAP TOOL=0 USED=0 AUTOMAP=spool_id')
        self.hh.run_gcode('MMU_SLICER_TOOL_MAP SKIP_AUTOMAP=1')
        self.setup_print('FILAMENT_NAMES=black,unused,black')
        self.assertEqual(self.maps.ttg_map, [0, 1, 2, 3])
        self.assertEqual(self.hh.errors, [])

    def test_bypass_does_not_require_spool_ids(self):
        self.hh.mmu._set_tool_selected(-2)
        self.hh.run_gcode('MMU_START_SETUP INITIAL_TOOL=0 REFERENCED_TOOLS=0')
        self.assertTrue(self.maps.slicer_tool_map['skip_automap'])
        self.assertEqual(self.maps.ttg_map, [0, 1, 2, 3])


class ColorAutomapTestCase(unittest.TestCase):

    def setUp(self):
        self.hh = session('boxturtle')
        self.hh.boot()
        self.assertEqual(self.hh.errors, [], 'bootup was not clean')

    def tearDown(self):
        self.hh.close()

    def load_gates(self, *gates):
        for gate, (color, material) in enumerate(gates):
            self.hh.run_gcode('MMU_GATE_MAP GATE=%d COLOR=%s MATERIAL=%s QUIET=1' % (gate, color, material or "''"))

    def automap_t0(self, color, material, strategy='color'):
        self.hh.run_gcode("MMU_SLICER_TOOL_MAP TOOL=0 COLOR=%s MATERIAL='%s' AUTOMAP=%s" % (color, material, strategy))

    def test_color_skips_same_color_gate_with_other_material(self):
        # Every match is mapped in turn, so PETG on the later gate would win
        self.load_gates(('ff0000', 'PLA'), ('000000', 'PLA'), ('000000', 'PETG'), ('ffffff', 'PLA'))
        self.automap_t0('000000', 'pla')
        self.assertEqual(self.hh.mmu.ttg_map[0], 1)
        self.assertEqual(self.hh.errors, [])

    def test_color_with_no_matching_material_errors_and_keeps_map(self):
        self.load_gates(('ff0000', 'PLA'), ('000000', 'PETG'), ('000000', 'PETG'), ('ffffff', 'PLA'))
        self.automap_t0('000000', 'PLA')
        self.assertEqual(self.hh.mmu.ttg_map[0], 0)
        self.assertTrue(any('No gates found for tool 0 with Color 000000 (material PLA)' in e
                            for e in self.hh.errors), self.hh.errors)

    def test_color_without_tool_material_matches_on_color_alone(self):
        self.load_gates(('ff0000', 'PLA'), ('ffffff', 'PLA'), ('000000', 'PETG'), ('ffffff', 'PLA'))
        self.automap_t0('000000', 'unknown')
        self.assertEqual(self.hh.mmu.ttg_map[0], 2)
        self.assertEqual(self.hh.errors, [])

    def test_color_matches_gate_without_material(self):
        self.load_gates(('ff0000', 'PLA'), ('ffffff', 'PLA'), ('000000', ''), ('ffffff', 'PLA'))
        self.automap_t0('000000', 'PLA')
        self.assertEqual(self.hh.mmu.ttg_map[0], 2)
        self.assertEqual(self.hh.errors, [])


if __name__ == '__main__':
    unittest.main()
