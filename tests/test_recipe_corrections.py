import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from adapt import build
from contract import ROOT, PROFILE, PROFILE_V2, PROFILE_V4
from recipe_corrections import apply, DATA

WEIGHTS = json.loads((ROOT / 'tools/local_additions.json').read_text()).get('weights', [])
# Rows the local weight overlay raises, as an upstream table writes them (weight 1).
WEIGHT_ROWS = ''.join(f"{w['text']}\t{w['code']}\t1\n" for w in WEIGHTS)

RULES = ROOT / 'recipe/wanxiang-v1/wanxiang_full_pinyin.yaml'
QUANPIN_RECIPE = ROOT / 'recipe/wanxiang-v1/wanxiang.schema.yaml'
PACK_IDS = ['personal-pack-quanpin', 'personal-pack-t9', 'personal-pack-xiaohe']
PACK_LINE = '\n  packs: [rerime_personal_pack]  #'
T9 = ROOT / 'recipe/wanxiang-v1/wanxiang_t9.schema.yaml'
MIXED_RECIPE = ROOT / 'recipe/wanxiang-v1/wanxiang_mixedcode.schema.yaml'
MIXED_ID = 'mixed-code-number-symbol-spellings'
MIXED_XIAOHE_ID = 'mixed-code-xiaohe-spellings'
SYMBOL_ID = 'symbol-code-punctuation'
SYMBOLS = ROOT / 'recipe/wanxiang-v1/rerime_symbols.yaml'
RECOGNIZER = ROOT / 'recipe/wanxiang-v1/rerime_symbol_recognizer.yaml'
XIAOHE_RECIPE = ROOT / 'recipe/wanxiang-v1/wanxiang_xiaohe.schema.yaml'


def fake_download(url, target):
    name = target.name
    if name == 'LICENSE':
        target.write_bytes((ROOT / 'recipe/wanxiang-v1/LICENSE').read_bytes())
        return
    schema = name.removesuffix('.dict.yaml')
    content = f'---\nname: {schema}\nversion: "1"\nsort: by_weight\n'
    if target.parent.name == 'original':
        content += f'import_tables:\n  - dicts/{schema}_fixture\n...\n'
    else:
        content += '...\n你好\tni hao\t10\n' + (WEIGHT_ROWS if schema == 'wanxiang_fixture' else '')
    target.write_text(content)


def algebra_rules(text):
    """The rule lines of a speller algebra block (or of a correction's lines), comments dropped."""
    if '\ntranslator:\n' in text:
        text = text[:text.index('\ntranslator:\n')]
    if '  algebra:' in text:
        text = text[text.index('  algebra:'):].split('\n', 1)[1]
    return [l.strip()[2:] for l in text.splitlines() if l.strip().startswith('- ')]


def spellings(rules, code):
    """librime's spelling algebra over one code: xlit, xform, derive, erase (boost formats $n, \\L, \\U)."""
    result = {code}
    for rule in rules:
        name = re.match(r'(xform|derive|xlit|erase)', rule).group(1)
        parts = rule[len(name) + 1:].split(rule[len(name)])
        if name == 'xlit':
            result = {s.translate(str.maketrans(parts[0], parts[1])) for s in result}
            continue
        if name == 'erase':
            result = {s for s in result if not re.fullmatch(parts[0], s)}
            continue
        pattern, case = re.compile(parts[0]), parts[1][1] if parts[1][:2] in ('\\L', '\\U') else None
        template = re.sub(r'\$(\d)', r'\\g<\1>', parts[1][2:] if case else parts[1])

        def replace(match):
            out = match.expand(template)
            return out.lower() if case == 'L' else out.upper() if case == 'U' else out
        out = set()
        for s in result:
            changed = pattern.sub(replace, s) if pattern.search(s) else s
            if name == 'derive' or changed == s:
                out.add(s)
            if changed:
                out.add(changed)
        result = out
    return result


class RecipeCorrectionsTests(unittest.TestCase):
    def test_every_build_corrects_the_adapted_copy_only(self):
        recipe_before = RULES.read_bytes()
        for revision in ('a' * 40, 'b' * 40):
            with self.subTest(revision=revision), tempfile.TemporaryDirectory() as tmp:
                work = Path(tmp)
                with patch('adapt.download', fake_download):
                    build(work, revision)
                adapted = (work / 'adapted/wanxiang_full_pinyin.yaml').read_text()
                for correction in json.loads(DATA.read_text())['corrections']:
                    if correction['file'] != 'wanxiang_full_pinyin.yaml':
                        continue
                    self.assertNotIn(correction['find'], adapted)
                    self.assertEqual(adapted.count(correction['replace']), 1)
                self.assertNotIn('([wtfghkz])ei', adapted)
                self.assertIn('derive/([wfghkz])ei$/$1ie/', adapted)
                receipt = json.loads((work / 'recipe-corrections-receipt.json').read_text())
                self.assertEqual([c['id'] for c in receipt['corrections']], ['tei-is-a-syllable'])
        # The locked recipe itself is never modified.
        self.assertEqual(RULES.read_bytes(), recipe_before)

    def test_nine_key_corrections_apply_to_v2_and_v4_builds_only(self):
        t9_before = T9.read_bytes()
        t9_ids = ['t9-rerime-script-translator', 't9-tail-completion']
        for profile, expected in [(PROFILE, ['tei-is-a-syllable']), (PROFILE_V2, ['tei-is-a-syllable', *t9_ids]),
                                  (PROFILE_V4, ['tei-is-a-syllable', *t9_ids, 'v4-deploys-xiaohe',
                                               'xiaohe-two-key-abbreviation', *PACK_IDS, MIXED_ID,
                                               MIXED_XIAOHE_ID, SYMBOL_ID])]:
            with self.subTest(profile=profile), tempfile.TemporaryDirectory() as tmp:
                work = Path(tmp)
                with patch('adapt.download', fake_download):
                    build(work, 'a' * 40, profile)
                receipt = json.loads((work / 'recipe-corrections-receipt.json').read_text())
                self.assertEqual([c['id'] for c in receipt['corrections']], expected)
                default = (work / 'adapted/default.custom.yaml')
                if profile == PROFILE:
                    self.assertFalse(default.exists())
                else:
                    self.assertEqual('wanxiang_xiaohe' in default.read_text(), profile == PROFILE_V4)
                if profile == PROFILE_V4:
                    # IME-561: the 小鹤 translator gains the two-key 简拼 key and (IME-710) the
                    # personal pack; nothing else changes.
                    xiaohe = (work / 'adapted/wanxiang_xiaohe.schema.yaml').read_text()
                    recipe = XIAOHE_RECIPE.read_text()
                    translator = xiaohe[xiaohe.index('\ntranslator:\n'):xiaohe.index('\npersonal_xiaohe:\n')]
                    self.assertEqual(translator.count('\n  rerime_two_key_abbreviation: true'), 1)
                    self.assertEqual(xiaohe.count('rerime_two_key_abbreviation'), 1)
                    self.assertEqual(translator.count(PACK_LINE), 1)
                    self.assertEqual(set(recipe.splitlines()) - set(xiaohe.splitlines()), set())
                    self.assertEqual(len(xiaohe.splitlines()), len(recipe.splitlines()) + 2)
                if profile != PROFILE:
                    schema = (work / 'adapted/wanxiang_t9.schema.yaml').read_text()
                    self.assertIn('  translators: [punct_translator, rerime_dual_script_translator, '
                                  'table_translator@personal_t9]', schema)
                    self.assertNotIn(' script_translator,', schema)
                    translator = schema[schema.index('\ntranslator:\n'):schema.index('\npersonal_t9:\n')]
                    self.assertEqual(translator.count('\n  rerime_tail_completion: true\n'), 1)
                    self.assertEqual(translator.count('\n  enable_completion: true'), 1)
                    # Only the two lines change; the tail completion key is the one added line,
                    # and v4 (IME-710) adds the personal pack line too.
                    removed = set(T9.read_text().splitlines()) - set(schema.splitlines())
                    self.assertEqual(removed, {'  translators: [punct_translator, script_translator, table_translator@personal_t9]',
                                               '  enable_completion: true'})
                    self.assertEqual(translator.count(PACK_LINE), int(profile == PROFILE_V4))
                    self.assertEqual(len(schema.splitlines()),
                                     len(T9.read_text().splitlines()) + 1 + int(profile == PROFILE_V4))
        self.assertEqual(T9.read_bytes(), t9_before)

    def test_v4_mounts_the_personal_pack_on_each_main_translator(self):
        # IME-710: one line per schema, directly under `dictionary: wanxiang` of the main
        # translator; the 我的词条 table translators stay; v1 and v2 builds get no pack.
        for profile in (PROFILE, PROFILE_V2, PROFILE_V4):
            with self.subTest(profile=profile), tempfile.TemporaryDirectory() as tmp:
                work = Path(tmp)
                with patch('adapt.download', fake_download):
                    build(work, 'a' * 40, profile)
                names = ['wanxiang.schema.yaml'] + ([] if profile == PROFILE else ['wanxiang_t9.schema.yaml']) \
                    + (['wanxiang_xiaohe.schema.yaml'] if profile == PROFILE_V4 else [])
                for name in names:
                    schema = (work / 'adapted' / name).read_text()
                    recipe = (ROOT / 'recipe/wanxiang-v1' / name).read_text()
                    self.assertEqual(schema.count('rerime_personal_pack'), int(profile == PROFILE_V4), name)
                    self.assertEqual(recipe.count('rerime_personal_pack'), 0, name)
                    if profile != PROFILE_V4:
                        continue
                    # Directly under the main translator's dictionary, inside its block.
                    at = schema.index('\n  dictionary: wanxiang' + PACK_LINE)
                    block = schema[schema.index('\ntranslator:\n'):at]
                    self.assertFalse(any(l and l[0] not in ' #' for l in block.splitlines()[2:]), name)
                    self.assertIn('table_translator@personal', schema, name)
                    self.assertEqual(set(recipe.splitlines()) - set(schema.splitlines()) -
                                     {'  translators: [punct_translator, script_translator, table_translator@personal_t9]',
                                      '  enable_completion: true'}, set(), name)
        # Repeat application of the pack corrections leaves a v4 copy as it was.
        data = json.loads(DATA.read_text())
        only = dict(data, corrections=[c for c in data['corrections'] if c['id'] in PACK_IDS])
        with tempfile.TemporaryDirectory() as tmp, patch('recipe_corrections.json.loads', return_value=only):
            output = Path(tmp) / 'adapted'
            output.mkdir()
            for name in ('wanxiang.schema.yaml', 'wanxiang_t9.schema.yaml', 'wanxiang_xiaohe.schema.yaml'):
                (output / name).write_bytes((ROOT / 'recipe/wanxiang-v1' / name).read_bytes())
            apply(output, PROFILE_V4)
            once = {n.name: n.read_bytes() for n in output.iterdir()}
            apply(output, PROFILE_V4)
            self.assertEqual({n.name: n.read_bytes() for n in output.iterdir()}, once)
        self.assertNotIn('rerime_personal_pack', QUANPIN_RECIPE.read_text())

    def test_v4_reads_mixed_code_numbers_and_symbols(self):
        # Upstream's own mixed rules replace the recipe's four tone-stripping lines in v4 only:
        # numbers read as Pinyin (20 = er shi), hyphens separate, leftover digits are erased.
        # This is the IME-751 correction alone; IME-783 amends it (next test).
        recipe_before = MIXED_RECIPE.read_bytes()
        data = json.loads(DATA.read_text())
        without = dict(data, corrections=[c for c in data['corrections'] if c['id'] != MIXED_XIAOHE_ID])
        for profile in (PROFILE, PROFILE_V2, PROFILE_V4):
            with self.subTest(profile=profile), tempfile.TemporaryDirectory() as tmp:
                work = Path(tmp)
                alone = work / 'corrections.json'
                alone.write_text(json.dumps(without))
                with patch('adapt.download', fake_download), patch('recipe_corrections.DATA', alone):
                    build(work, 'a' * 40, profile)
                schema = (work / 'adapted/wanxiang_mixedcode.schema.yaml').read_text()
                recipe = MIXED_RECIPE.read_text()
                if profile != PROFILE_V4:
                    self.assertEqual(schema, recipe)
                    continue
                removed = set(recipe.splitlines()) - set(schema.splitlines())
                added = [l for l in schema.splitlines() if l not in recipe.splitlines()]
                self.assertEqual(removed, {"    - xlit/āáǎàōóǒòēéěèīíǐìūúǔùǖǘǚǜüńňǹ/aaaaooooeeeeiiiiuuuuvvvvvnnn/", '  algebra:'})
                self.assertEqual(len([l for l in added if l.startswith('    - ')]), 54)  # 3 of the 57 equal recipe lines
                algebra = schema[schema.index('  algebra:'):schema.index('\ntranslator:\n')]
                rules = [l.strip()[2:] for l in algebra.splitlines()[1:]]
                self.assertEqual(len(rules), 57)
                self.assertIn("derive/([2-9])0(?!0)/$1'shí'/", rules)
                self.assertIn("derive/2/'èr'/", rules)
                self.assertIn("derive/-/'/", rules)
                self.assertEqual(rules[-1], "erase/.*[\\-+'_#@\\.·0-9].*$/")
                self.assertLess(rules.index("derive/2/'èr'/"), rules.index("xform/'//"))
        self.assertEqual(MIXED_RECIPE.read_bytes(), recipe_before)

    def test_v4_mixed_code_also_reads_xiaohe_codes(self):
        # IME-783: the one mixed prism carries upstream's 小鹤双拼 spellings beside 全拼's. The
        # 全拼 rules run on a copy whose reading boundaries are marked !, so no 小鹤 rule touches
        # it; every other spelling takes the 小鹤 block verbatim; the marks are removed last.
        data = json.loads(DATA.read_text())
        first = next(c for c in data['corrections'] if c['id'] == MIXED_ID)
        amend = next(c for c in data['corrections'] if c['id'] == MIXED_XIAOHE_ID)
        self.assertEqual(amend['amends'], MIXED_ID)
        self.assertTrue(first['replace'].endswith(amend['find']))
        for profile in (PROFILE, PROFILE_V2, PROFILE_V4):
            with self.subTest(profile=profile), tempfile.TemporaryDirectory() as tmp:
                work = Path(tmp)
                with patch('adapt.download', fake_download):
                    build(work, 'a' * 40, profile)
                schema = (work / 'adapted/wanxiang_mixedcode.schema.yaml').read_text()
                if profile != PROFILE_V4:
                    self.assertEqual(schema, MIXED_RECIPE.read_text())
                    continue
                rules = algebra_rules(schema)
                derivation = algebra_rules(first['replace'])[:49]
                quanpin = algebra_rules(first['replace'])[49:]
                xiaohe = [quanpin[0]] + algebra_rules(amend['replace'])[4:-1]
                self.assertEqual(rules[:49], derivation)
                self.assertEqual(rules[49:53], [quanpin[0], "derive/^|'/!/", 'derive/^!([nl])ue$/!$1ve/',
                                                'derive/^!([jqxy])u/!$1v/'])
                self.assertEqual(rules[53:], xiaohe[1:] + ['xform/!//'])
                self.assertEqual(len(xiaohe), 32)
                self.assertNotIn("xform/'//", rules)
                # Every code keeps exactly its 全拼 spellings and gains exactly its 小鹤 ones.
                for code, quanpin_typed, xiaohe_typed in [
                        ("B'zhàn", 'bzhan', 'bvj'), ('jiān-20', 'jianershi', 'jmerui'),
                        ("T'xù'shān", 'txushan', 'txuuj'), ("kǎ'lā'OK", 'kalaok', 'kala' + 'ok'),
                        ("lüè'duó", 'lveduo', 'ltdo'), ("jù'zi", 'jvzi', 'jvzi'), ('USB-C', 'usbc', 'usbc')]:
                    old = spellings(derivation + quanpin, code)
                    new = spellings(rules, code)
                    self.assertEqual(new, old | spellings(derivation + xiaohe, code), code)
                    self.assertIn(quanpin_typed, old, code)
                    self.assertIn(xiaohe_typed, new, code)
                    self.assertFalse(any('!' in s for s in new), code)
        # Repeat application leaves the corrected copy as it was.
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / 'adapted'
            output.mkdir()
            (output / 'wanxiang_mixedcode.schema.yaml').write_bytes(MIXED_RECIPE.read_bytes())
            only = dict(data, corrections=[first, amend])
            with patch('recipe_corrections.json.loads', return_value=only):
                apply(output, PROFILE_V4)
                once = (output / 'wanxiang_mixedcode.schema.yaml').read_bytes()
                apply(output, PROFILE_V4)
            self.assertEqual((output / 'wanxiang_mixedcode.schema.yaml').read_bytes(), once)
            # A copy carrying the amended correction's own text (no amendment) is also accepted
            # by the first and then amended; one with the recipe's line still present is not.
            broken = once.decode().replace('    - xform/!//\n', '')
            (output / 'wanxiang_mixedcode.schema.yaml').write_text(broken)
            with patch('recipe_corrections.json.loads', return_value=only), \
                    self.assertRaisesRegex(ValueError, 'recipe-correction-missing:' + MIXED_ID):
                apply(output, PROFILE_V4)

    def test_v4_recognizes_every_step_of_a_symbol_code_with_punctuation(self):
        # Rime takes `-`, `.` or `?` into the input only while the recognizer matches, so each
        # step of a code that already holds such a mark must be listed: v. on the way to v.a.
        def punct(text):
            return json.loads(re.search(r'  punct: (".*")\n', text).group(1))

        def steps(prefix, text):
            codes = [json.loads(f'"{c}"') for c in re.findall(r'^  "((?:[^"\\]|\\.)*)":', text, re.M)]
            return {c[:end] for c in codes if c[0] == prefix for end in range(2, len(c) + 1)
                    if re.search('[-.?]', c[:end])}
        before = RECOGNIZER.read_bytes()
        wanted = steps('v', SYMBOLS.read_text())
        missing = {s for s in wanted if not re.fullmatch(punct(before.decode()), s)}
        self.assertEqual(len(missing), 98)
        self.assertLessEqual({'v-', 'v.', 'v?', 'vb.', 'v.a', 'v?e'}, missing)
        for profile in (PROFILE, PROFILE_V2, PROFILE_V4):
            with self.subTest(profile=profile), tempfile.TemporaryDirectory() as tmp:
                work = Path(tmp)
                with patch('adapt.download', fake_download):
                    build(work, 'a' * 40, profile)
                adapted = work / 'adapted' / RECOGNIZER.name
                if profile != PROFILE_V4:
                    self.assertEqual(adapted.read_bytes(), before)
                    continue
                pattern = punct(adapted.read_text())
                self.assertEqual({s for s in wanted if not re.fullmatch(pattern, s)}, set())
                # Exactly the missing steps are added; the `abc` pattern is as it was.
                added = pattern.removeprefix(punct(before.decode()).split(')|/')[0] + '|').split(')|/')[0]
                self.assertEqual({'v' + s.replace('\\', '') for s in added.split('|')}, missing)
                self.assertEqual(adapted.read_text().split('\n')[2:], before.decode().split('\n')[2:])
                # A mark that starts no symbol code still pages or commits.
                for text in ('v', 'va.', 'vx-', 'v.q', 'v-b', 'nv.', 'video.', 'n-', 'n.'):
                    self.assertFalse(re.fullmatch(pattern, text), text)
                # 小鹤 derives its table from the corrected pattern.
                xiaohe = (work / 'adapted/rerime_xiaohe_symbols.yaml').read_text()
                self.assertEqual({s for s in steps('V', xiaohe) if not re.fullmatch(punct(xiaohe), s)}, set())
                only = json.loads(DATA.read_text())
                only['corrections'] = [c for c in only['corrections'] if c['id'] == SYMBOL_ID]
                once = adapted.read_bytes()
                with patch('recipe_corrections.json.loads', return_value=only):
                    apply(work / 'adapted', PROFILE_V4)
                self.assertEqual(adapted.read_bytes(), once)
        self.assertEqual(RECOGNIZER.read_bytes(), before)

    def test_an_amendment_must_follow_its_target_in_the_same_file(self):
        data = json.loads(DATA.read_text())
        amend = next(c for c in data['corrections'] if c['id'] == MIXED_XIAOHE_ID)
        others = [c for c in data['corrections'] if c['id'] != MIXED_XIAOHE_ID]
        first_index = next(i for i, c in enumerate(others) if c['id'] == MIXED_ID)
        cases = {'before': others[:first_index] + [amend] + others[first_index:],
                 'unknown': others + [dict(amend, amends='no-such-correction')],
                 'other-file': others + [dict(amend, file='wanxiang.schema.yaml')],
                 'other-profiles': others + [dict(amend, profiles=['wanxiang-ios-arm64-rime1161-v2'])],
                 'twice': others + [amend, dict(amend, id='second')]}
        for name, corrections in cases.items():
            with self.subTest(case=name), tempfile.TemporaryDirectory() as tmp, \
                    patch('recipe_corrections.json.loads', return_value=dict(data, corrections=corrections)):
                with self.assertRaisesRegex(ValueError, 'recipe-correction-amends:'):
                    apply(Path(tmp), PROFILE_V4)

    def test_profile_scoped_corrections_must_apply_in_their_profile(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / 'adapted'
            output.mkdir()
            (output / 'wanxiang_full_pinyin.yaml').write_bytes(RULES.read_bytes())
            apply(output, PROFILE)  # The v1 build has no nine-key schema and needs none.
            with self.assertRaisesRegex(ValueError, 'recipe-correction-missing:t9-rerime-script-translator'):
                apply(output, PROFILE_V2)
            (output / 'wanxiang_t9.schema.yaml').write_bytes(T9.read_bytes())
            apply(output, PROFILE_V2)
            once = (output / 'wanxiang_t9.schema.yaml').read_bytes()
            apply(output, PROFILE_V2)
            self.assertEqual((output / 'wanxiang_t9.schema.yaml').read_bytes(), once)
        data = json.loads(DATA.read_text())
        for scope in ([], ['wanxiang-ios-arm64-rime1161-v3']):
            bad = dict(data, corrections=[dict(data['corrections'][0], profiles=scope)])
            with self.subTest(scope=scope), tempfile.TemporaryDirectory() as tmp, \
                    patch('recipe_corrections.json.loads', return_value=bad):
                output = Path(tmp) / 'adapted'
                output.mkdir()
                (output / 'wanxiang_full_pinyin.yaml').write_bytes(RULES.read_bytes())
                with self.assertRaisesRegex(ValueError, 'recipe-correction-profiles:tei-is-a-syllable'):
                    apply(output, PROFILE)

    def test_repeat_application_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / 'adapted'
            output.mkdir()
            (output / 'wanxiang_full_pinyin.yaml').write_bytes(RULES.read_bytes())
            apply(output)
            once = (output / 'wanxiang_full_pinyin.yaml').read_bytes()
            apply(output)
            self.assertEqual((output / 'wanxiang_full_pinyin.yaml').read_bytes(), once)

    def test_a_changed_or_missing_rule_stops_the_build(self):
        for text in ('speller:\n  algebra:\n    - derive/([wtfghkz])ei$/$1ie/  # upstream reworded\n',
                     'speller:\n  algebra:\n    - erase/^xx$/\n'):
            with self.subTest(text=text), tempfile.TemporaryDirectory() as tmp:
                output = Path(tmp) / 'adapted'
                output.mkdir()
                (output / 'wanxiang_full_pinyin.yaml').write_text(text)
                with self.assertRaisesRegex(ValueError, 'recipe-correction-missing:tei-is-a-syllable'):
                    apply(output)

    def test_corrected_rules_keep_every_other_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / 'adapted'
            output.mkdir()
            original = RULES.read_text()
            (output / 'wanxiang_full_pinyin.yaml').write_text(original)
            apply(output)
            corrected = (output / 'wanxiang_full_pinyin.yaml').read_text()
            removed = set(original.splitlines()) - set(corrected.splitlines())
            added = set(corrected.splitlines()) - set(original.splitlines())
            self.assertEqual(removed, {'  - derive/([wtfghkz])ei$/$1ie/'})
            self.assertEqual(len(added), 1)
            self.assertEqual(len(original.splitlines()), len(corrected.splitlines()))


if __name__ == '__main__':
    unittest.main()
