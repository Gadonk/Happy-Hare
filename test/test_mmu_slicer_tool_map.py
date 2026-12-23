# Happy Hare slicer tool map tests: MMU_SLICER_TOOL_MAP argument checking and the
# slicer/gate count sanity check in MMU_START_SETUP (whose body runs for real here).
#
#   ./venv/bin/python -m unittest test.test_mmu_slicer_tool_map
#
# This file may be distributed under the terms of the GNU GPLv3 license.

import json
import logging
from pathlib import Path
import shlex
import tempfile
import unittest
from unittest.mock import patch

from test.hh import session
from test.hh.moonraker import install_component_stubs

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

    def pipspool_job(self, slots, extra='', mixed='', body=None, repeated=()):
        server = install_component_stubs()

        def block(sid):
            return ('; PipSpool: begin managed spool ID\nSET_ACTIVE_SPOOL ID=%s\n'
                    '; PipSpool: end managed spool ID' % sid)

        if body is None:
            body = block(3) + '\n' + block(55)
        setup = ('MMU_START_SETUP INITIAL_TOOL=1 REFERENCED_TOOLS=!referenced_tools! '
                 'TOOL_COLORS=!colors! PURGE_VOLUMES=0 ' + extra)
        with tempfile.TemporaryDirectory() as d:
            src, dst = Path(d) / 'in.gcode', Path(d) / 'out.gcode'
            metadata = ''
            for row in (slots, *repeated):
                scripts = [block(s) if isinstance(s, int) else s for s in row]
                metadata += '; filament_start_gcode = ' + ';'.join(json.dumps(s) for s in scripts) + '\n'
            src.write_text('; generated by OrcaSlicer 2.6.0-dev\n' + setup + '\nT1\n' + body +
                           '\nG1 X1 Y2\nT0\nG1 X2 Y3\n; filament_colour = ' +
                           ';'.join(['#000000'] * len(slots)) + '\n' +
                           ('; filament_is_mixed = ' + mixed + '\n' if mixed else '') +
                           metadata)
            data = server.parse_gcode_file(src)
            with patch.object(server, 'args', None, create=True):
                server.process_file(src, dst, True, *data[1:8], data[9])
            lines = dst.read_text().splitlines()
            self.assertTrue(lines[2].startswith('MMU_START_SETUP '))
            return lines

    def run_pipspool_job(self, lines):
        self.hh.printer.harness_macro_effects['_MMU_PIPSPOOL_ACTIVATE'] = (
            lambda macro, gcmd: macro.run_body(gcmd))
        calls = []
        self.hh.gcode.register_command('SET_ACTIVE_SPOOL', lambda cmd: calls.append(cmd.get_int('ID')))
        for line in lines:
            if line.startswith(('MMU_START_SETUP ', '_MMU_PIPSPOOL_ACTIVATE ', 'SET_ACTIVE_SPOOL ')):
                self.hh.run_gcode(line)
        return calls

    def test_pipspool_uses_metadata_order_and_only_suppresses_managed_calls(self):
        lines = self.pipspool_job([55, 3], extra='SPOOL_IDS=!spool_ids!')
        self.assertIn('SPOOL_IDS=55,3', lines[2])
        self.assertEqual(self.run_pipspool_job(lines + ['SET_ACTIVE_SPOOL ID=9']), [9])
        self.assertEqual(self.maps.ttg_map[:2], [1, 0])
        self.assertEqual(self.maps.slicer_tool_map['initial_tool'], 1)

    def test_pipspool_other_strategy_forwards_calls(self):
        sw = self.hh.printer.lookup_object('gcode_macro _MMU_SOFTWARE_VARS')
        sw.variables = dict(sw.variables, automap_strategy='none')
        self.assertEqual(self.run_pipspool_job(self.pipspool_job([55, 3])), [3, 55])

    def test_pipspool_bypass_forwards_calls(self):
        self.hh.mmu._set_tool_selected(-2)
        self.assertEqual(self.run_pipspool_job(self.pipspool_job([55, 3])), [3, 55])

    def test_pipspool_duplicate_blocks_rejected(self):
        block = '; PipSpool: begin managed spool ID\nSET_ACTIVE_SPOOL ID=3\n; PipSpool: end managed spool ID'
        lines = self.pipspool_job([55, block + '\n' + block])
        with self.assertRaisesRegex(self.hh.gcode.error, 'positive Spoolman'):
            self.run_pipspool_job(lines)
        self.assertEqual(self.maps.ttg_map[:2], [0, 1])

    def test_pipspool_conflicting_metadata_stops_before_remap(self):
        lines = self.pipspool_job([3, 55], repeated=([55, 3], [3, 55]))
        with self.assertRaisesRegex(self.hh.printer.command_error, 'Conflicting.*filament_start_gcode'):
            self.run_pipspool_job(lines)
        self.assertEqual(self.maps.ttg_map[:2], [0, 1])

    def test_pipspool_empty_metadata_cannot_erase_ids(self):
        lines = self.pipspool_job([55, 3], repeated=(['', ''],))
        with self.assertRaisesRegex(self.hh.printer.command_error, 'Conflicting.*filament_start_gcode'):
            self.run_pipspool_job(lines)

    def test_pipspool_identical_repeated_metadata_is_valid(self):
        lines = self.pipspool_job([55, 3], repeated=([55, 3],))
        self.assertEqual(self.run_pipspool_job(lines), [])
        self.assertEqual(self.maps.ttg_map[:2], [1, 0])

    def test_pipspool_explicit_ids_override_conflicting_metadata(self):
        lines = self.pipspool_job([3, 55], extra='SPOOL_IDS=55,3', repeated=([55, 3],))
        self.assertEqual(self.run_pipspool_job(lines), [])
        self.assertEqual(self.maps.ttg_map[:2], [1, 0])

    def test_pipspool_stops_at_end_of_print(self):
        block = '; PipSpool: begin managed spool ID\nSET_ACTIVE_SPOOL ID=3\n; PipSpool: end managed spool ID'
        for end in ('  MMU_END', 'mmu_end', '\tMmU_EnD UNLOAD=1', 'MMU_END;done'):
            with self.subTest(end=end):
                lines = self.pipspool_job([55, 3], body=block + '\n' + end + '\n' + block)
                self.assertEqual(lines.count('_MMU_PIPSPOOL_ACTIVATE ID=3'), 1)
                self.assertEqual(lines.count('SET_ACTIVE_SPOOL ID=3'), 1)

    def test_pipspool_skip_forwards_calls(self):
        self.hh.run_gcode('MMU_SLICER_TOOL_MAP SKIP_AUTOMAP=1')
        self.assertEqual(self.run_pipspool_job(self.pipspool_job([55, 3])), [3, 55])

    def test_pipspool_explicit_ids_win(self):
        lines = self.pipspool_job([3, 55], extra='SPOOL_IDS=55,3')
        self.assertEqual(lines[2].count('SPOOL_IDS='), 1)
        self.assertEqual(self.run_pipspool_job(lines), [])
        self.assertEqual(self.maps.ttg_map[:2], [1, 0])

    def test_pipspool_virtual_and_unused_slots(self):
        lines = self.pipspool_job([55, 88, 3, ''], mixed='0,1,0,0')
        self.assertIn('SPOOL_IDS=55,3,', lines[2])
        self.assertEqual(self.run_pipspool_job(lines), [])
        self.assertEqual(self.maps.ttg_map[:2], [1, 0])

    def test_pipspool_partial_metadata_stops_before_remap(self):
        lines = self.pipspool_job([55, 'SET_ACTIVE_SPOOL ID=3'])
        with self.assertRaisesRegex(self.hh.gcode.error, 'positive Spoolman'):
            self.run_pipspool_job(lines)
        self.assertEqual(self.maps.ttg_map[:2], [0, 1])

    def test_pipspool_preserves_unmanaged_and_incomplete_blocks(self):
        body = ('SET_ACTIVE_SPOOL ID=8\n; PipSpool: begin managed spool ID\n'
                'SET_ACTIVE_SPOOL ID=7\nM117 custom\n; PipSpool: end managed spool ID\n'
                '; PipSpool: begin managed spool ID\nSET_ACTIVE_SPOOL ID=6')
        lines = self.pipspool_job([55, 3], body=body)
        self.assertIn(body, '\n'.join(lines))
        self.assertEqual(self.run_pipspool_job(lines), [8, 7, 6])

    def test_pipspool_absent_keeps_name_fallback(self):
        lines = self.pipspool_job(['', ''], extra='SPOOL_IDS=!spool_ids! FILAMENT_NAMES="(#55) A,(#3) B"', body='')
        self.assertNotIn('SPOOL_IDS=', lines[2])
        self.assertEqual(self.run_pipspool_job(lines), [])
        self.assertEqual(self.maps.ttg_map[:2], [1, 0])

    def check_orca_profiles(self, first, explicit=False, mixed=None):
        server = install_component_stubs()
        names = [first, '(#3) PLA Blue']
        profiles = names + ([mixed] if mixed else [])
        setup = ('MMU_START_SETUP INITIAL_TOOL=0 REFERENCED_TOOLS=!referenced_tools!'
                 ' TOOL_COLORS=!colors! PURGE_VOLUMES=0 FILAMENT_NAMES=!filament_names!')
        if explicit:
            setup += ' SPOOL_IDS=55,3'
        with tempfile.NamedTemporaryFile(mode='w', suffix='.gcode') as f:
            f.write('; generated by OrcaSlicer 2.3.0 on 2025-01-01 at 12:00:00\n')
            f.write(setup + '\nT0\nT1\n')
            f.write('; filament_colour = #FF0000;#0000FF' + (';#770077' if mixed else '') + '\n')
            if mixed:
                f.write('; filament_is_mixed = 0,0,1\n')
            f.write('; filament_settings_id = ' + ';'.join('"%s"' % n for n in profiles) + '\n')
            f.flush()
            metadata = server.parse_gcode_file(f.name)
        self.assertEqual(metadata[1], [0, 1])
        self.assertEqual(metadata[3], ['FF0000', '0000FF'])
        line = server.add_placeholder(setup, *metadata[1:8])

        # The harness regex cannot join adjacent quoted fields or reject unmatched
        # quotes. Use Klipper's extended-command shlex rules for these two commands.
        parse = self.hh.gcode._parse

        def parse_profile_command(raw):
            command, params, line = parse(raw)
            if command in ('MMU_START_SETUP', 'MMU_SLICER_TOOL_MAP'):
                lexer = shlex.shlex(line.split(None, 1)[1], posix=True)
                lexer.whitespace_split = True
                lexer.commenters = '#;'
                params = dict(arg.split('=', 1) for arg in lexer)
            return command, params, line

        with patch.object(self.hh.gcode, '_parse', parse_profile_command):
            self.hh.run_gcode(line)
        self.assertEqual(self.maps.ttg_map[:2], [1, 0])
        tools = self.maps.slicer_tool_map['tools']
        self.assertEqual([tools['0']['name'], tools['1']['name']], names)
        self.assertEqual(self.hh.errors, [])

    def test_orca_quoted_profiles(self):
        self.check_orca_profiles('(#55) PLA Red Ruby')

    def test_orca_profile_comma(self):
        self.check_orca_profiles('(#55) PLA Red, Ruby')

    def test_orca_profile_apostrophe(self):
        self.check_orca_profiles("(#55) PLA Ruby's Red")

    def test_orca_profile_comma_explicit_ids(self):
        self.check_orca_profiles('(#55) PLA Red, Ruby', explicit=True)

    def test_orca_profile_apostrophe_explicit_ids(self):
        self.check_orca_profiles("(#55) PLA Ruby's Red", explicit=True)

    def test_orca_virtual_profile(self):
        self.check_orca_profiles('(#55) PLA Red Ruby', mixed='Virtual blend')

    def test_orca_virtual_profile_comma(self):
        self.check_orca_profiles('(#55) PLA Red Ruby', mixed='Virtual, blend')

    def test_orca_combined_punctuation_and_literal_percent(self):
        self.check_orca_profiles("(#55) Ruby's Red, 100% %2C %25")

    def test_explicit_ids_without_profile_names(self):
        self.setup_print('SPOOL_IDS=55,,3')
        self.assertEqual(self.maps.ttg_map, [1, 1, 0, 3])
        self.assertEqual(self.hh.errors, [])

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
