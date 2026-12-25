# ReRime corrections to Wanxiang spelling rules

## Problem

The pinned recipe's `wanxiang_full_pinyin.yaml` carries upstream Wanxiang typo
derivations. One of them, `derive/([wtfghkz])ei$/$1ie/`, turns the real syllable
`tei` (忒) into the spelling `tie`. Typing a correct `tie` (铁, 贴) therefore also
matches 忒 without any correction mark. Of the 38 typo derivations it is the only
one that collides with a real syllable. The others are transpositions that
only take effect when the letters were actually swapped. They are kept, because
they are how swapped-letter typos get fixed.

## Mechanism

`tools/recipe_corrections.json` lists exact rule-line replacements. `adapt.build`
applies them to the adapted copy right after copying the locked recipe, before
upstream tables are fetched and before glyph qualification and compilation. So
the compiled `wanxiang.schema.yaml` and `wanxiang.prism.bin` carry the corrected
rules, and the on-device fuzzy Pinyin prism, which reuses the compiled algebra,
inherits them.

- The locked recipe and `locks/recipe.json` stay byte-identical. The package keeps
  the same `recipe_sha256`, so current App trust lists accept it without an App
  update.
- Repeat application is idempotent.
- If a listed rule line is neither present nor already corrected, the build fails
  with `recipe-correction-missing:<id>`. A future recipe refresh therefore cannot
  silently bring a corrected rule back or leave a stale correction behind; it
  needs review.
- Upstream Release synchronization fetches only `*.dict.yaml` and `LICENSE`, so it
  cannot reintroduce the rule. The rule could only return through a deliberate
  recipe refresh, and the check above catches that.
- `recipe-corrections-receipt.json` (data hash, corrected file hashes) goes into the
  corresponding-source archive. The tool and data change the producer tool digest,
  so the next release run builds and publishes a new package revision.

Current corrections:

- `tei-is-a-syllable` narrows the rule to `derive/([wfghkz])ei$/$1ie/`. After it,
  none of the typo derivations collides with a real syllable.
- `t9-rerime-script-translator` and `t9-tail-completion` (IME-545, v2 and v4) turn on
  ReRime's nine-key tail completion in `wanxiang_t9.schema.yaml`; see below.
- `v4-deploys-xiaohe` (IME-554, v4 only) adds `wanxiang_xiaohe` to `default.custom.yaml`'s
  `schema_list` patch, so v4 builds compile the 小鹤 prism and list the schema. v2 keeps the
  file unchanged. See [小鹤双拼 profile](xiaohe-shuangpin.md).
- `xiaohe-two-key-abbreviation` (ReRime IME-558/IME-561, v4 only) adds
  `translator/rerime_two_key_abbreviation: true` to `wanxiang_xiaohe.schema.yaml`: two
  letters that read as one 小鹤 code are also read as two abbreviated syllables in ReRime's
  translator. See [小鹤双拼 profile](xiaohe-shuangpin.md).

- `personal-pack-quanpin`, `personal-pack-t9` and `personal-pack-xiaohe` (ReRime IME-710, v4
  only) add `packs: [rerime_personal_pack]` to the main translator of `wanxiang`, `wanxiang_t9`
  and `wanxiang_xiaohe`, directly under `dictionary: wanxiang`. See below.

- `mixed-code-number-symbol-spellings` (ReRime IME-751, v4 only) replaces the mixed-code schema's
  four tone-stripping rules with upstream's own `mixed/混合派生` and `mixed/全拼` rules (57 lines,
  revision `4f2ca311`), so codes with digits and symbols can be typed (`jianershi` 歼-20, `usbc`
  USB-C, `jiabaliu` +86). Before it, 344 of the 1,844 mixed entries could never be typed.
- `mixed-code-xiaohe-spellings` (ReRime IME-783, v4 only) amends the correction above so the same
  prism also holds 小鹤双拼 spellings (`bvj` B站, `txuuj` T恤衫, `jmerui` 歼-20). See below.
- `symbol-code-punctuation` (found in ReRime IME-836, v4 only) lets symbol codes with `-`, `.`
  or `?` be typed key by key (`v.a` ȧ, `v-a` ā, `v?e` ẻ, `vb.` ḃ). See below.

A correction may name `profiles`. It then applies only to builds of those profiles
(the nine-key schema is not part of a v1 build, and only v4 lists the 小鹤 schema), and within them it must apply like
any other: a missing file or rule line stops the build. A correction without
`profiles` applies to every profile.

## Nine-key tail completion (IME-545)

librime completes a short last syllable only when the digits cannot be read
entirely as whole syllables. On a phone pad they nearly always can (2, 3 and 6 are
the syllables a, e and o), so 7443 reads si'ge and never offers 是的 (shi'd…), and
5468 offers 李牧 before 今天. ReRime's App and keyboard carry their own copy of
librime 1.16.1's script translator, registered as `rerime_dual_script_translator`
from App build 63 (ReRime IME-315), which can complete the last one or two letters
anyway (ReRime IME-532). Two corrections turn it on:

- `translators:` names `rerime_dual_script_translator` in place of
  `script_translator`;
- `translator/rerime_tail_completion: true`.

An App that registers the translator but predates the key ignores the key and
behaves as before. An App without the translator (build 62, the first nine-key
build) would lose nine-key candidates, so the v2 profile's minimum App build is 63
(`locks/release.json`); such an App keeps its installed dictionary. The source-free
consumer uses librime's stock translator, so it checks that the compiled schema
names ReRime's translator once and carries the key, then types its nine-key cases
with the stock translator in its scratch copy (`t9_rerime_translator`,
`t9_tail_completion` in the consumer receipt). ReRime's `nine-key.ranking-benchmark`
measures the ranking itself.

A correction may name `amends`: an earlier correction of the same file and profiles whose
replacement it rewrites in part. Each still has to apply in its build; on repeat application the
amended one counts as applied when its own `find` is gone and the amending replacement stands.
An `amends` that names no earlier correction, another file or other profiles, or a correction
already amended, stops the build with `recipe-correction-amends:<id>`.

To correct another upstream rule, add an entry with the exact `find` line
(including indentation and newline), its `replace` line, a reason and the
evidence, then run the tests.

## Imported personal words as a dictionary pack (IME-710)

ReRime's App compiles the person's imported 我的词条 into a librime dictionary pack,
`rerime_personal_pack.table.bin`, coded with this dictionary's toned syllables, and stages it
in front of the package's `build/` (ReRime ADR 0035). One pack serves all three schemas,
because each reads `dictionary: wanxiang` through its own prism: an imported word is typed by
full Pinyin, 简拼, a partial last syllable, nine-key digits or 小鹤 codes, completes and joins
sentences like any dictionary word, at weight 10,000. librime treats `packs` as optional
(`Dictionary::Load`): with no pack table, the case for everyone without imports and for every
App that builds none, the dictionary loads exactly as before, and a deployment logs that the
pack has neither source nor table and goes on. The `table_translator@personal*` 我的词条 tables
stay in the schemas, so Apps that write those tables keep working; an App that builds the pack
writes them only for rows the pack cannot hold. The pack is user data: it is never in a
package, its manifest or the corresponding source. The consumer checks that a v4 build mounts
the pack once in each main translator and types every case with no pack present.

## 小鹤双拼 spellings in the mixed-code prism (IME-783)

The 小鹤 schema mounts the mixed-code table (`table_translator@mixed`, `dictionary:
wanxiang_mixedcode`) through the prism of the same name, which the `wanxiang_mixedcode` schema
compiles. Desktop Rime compiles one scheme's spellings into it: `mixed/全拼` or, for a 小鹤 user,
`mixed/小鹤双拼`. ReRime ships both schemes in one package, so with 全拼 spellings only, 1,363 of
the 1,583 mixed entries that contain Chinese could not be typed with 小鹤 keys (ReRime IME-776).
A second prism would be a new runtime file, and the v4 file inventory that installed Apps verify
admits none, so the one prism carries both:

- the 49 `混合派生` rules and the tone `xlit`, unchanged;
- `derive/^|'/!/` makes a copy of every spelling with each reading boundary (and its start)
  marked `!`. That copy takes the `mixed/全拼` rules: their apostrophe removal is the marks, and
  their first-syllable `v` rules are anchored after the leading mark. Every `mixed/小鹤双拼` rule
  is anchored at the start or an apostrophe, so none can touch a marked copy;
- the unmarked spellings take the `mixed/小鹤双拼` block verbatim (revision `4f2ca311`), ending in
  lower case and the erase of anything with a digit or symbol;
- `xform/!//` removes the marks.

The result is, code for code, the 全拼 spellings of the amended correction plus upstream's 小鹤
ones (`tests/test_recipe_corrections.py` checks this on sample codes; ReRime IME-783 checked all
1,828 codes and measured the effect). 全拼 also accepts a 小鹤 spelling of a mixed entry (`bvj`
B站): mixed entries stay behind the Chinese candidates in both schemes, and ReRime measured no
change in the first nine candidates of 1,388 common 全拼 inputs. The prism grows from 438,200 to
about 629,000 bytes. The consumer types `jmerui` → 歼-20 in 小鹤 (`xh-mixed-word`).

## Symbol codes with a mark

Rime takes a mark into the input only while `recognizer/patterns/punct` matches the input so
far. The pinned pattern lists finished codes, and it lacks 91 finished codes with `.` or `?`
and 7 prefixes that are no code themselves (`v-`, `v.`, `v?`, `v-.`, `v?b`, `vU.`, `v--`). So
107 of the 13,109 `v` codes in `rerime_symbols.yaml` stopped halfway: `-` turned the candidate
page, and `.` or `?` committed. The correction adds those 98 alternatives and nothing else. In
v4 the 小鹤 table takes its pattern from the corrected line, so `V.a` works too.

The cost: after a lone `v` in 全拼 (`V` in 小鹤), and after the letters that take a dot (`vb`,
`vd`, `vU` …), these marks continue the code instead of paging or committing. `v-a` could never
be typed otherwise. After any other input they page or commit as before. The `/` twins (`/.a`)
were always recognized.

This is an engine-level fix. ReRime's keyboard sends only letters, nine-key digits and its
editing keys to Rime; a number or symbol key commits the composition and inserts the mark
itself (`dispatchDirectInputKey`), so on the keyboard these codes, and the side effect above,
are out of reach, and the symbols are picked in the Space symbol browser.

## Verification

- `tests/test_recipe_corrections.py` covers:
  - two isolated upstream adaptation runs correct the adapted copy and leave the
    recipe untouched;
  - the nine-key corrections apply to v2 and v4 builds only, change exactly their two
    lines and add the one key, and must apply in those builds; the 小鹤 schema-list
    correction and the two-key 简拼 key apply to v4 only, the key once in the 小鹤
    translator with every recipe line kept;
  - the personal pack line is added to the three main translators of v4 builds only,
    directly under their dictionary, and the 我的词条 table translators stay;
  - the mixed-code algebra of v4 builds: upstream's number and symbol rules (IME-751), and
    with the 小鹤 amendment exactly the 全拼 spellings plus the 小鹤 ones on sample codes
    (IME-783); an amendment must follow its target in the same file and profiles;
  - the symbol code pattern of v4 builds: every step of every code with a mark is recognized,
    exactly the 98 missing alternatives are added, in 全拼 and 小鹤;
  - repeat application is idempotent;
  - a reworded or missing rule stops the build;
  - only the one rule line changes.
- The consumer tool can assert only that a candidate is present, not that one is
  absent.
