import assert from 'node:assert/strict'
import { test } from 'node:test'
import { patchMultiUserNsh } from '../scripts/build_win.mjs'

// 保留原模板片段，构建改写 node_modules 后仍能复测首次替换。
const prefix = [
  "  !macro setInstallModePerUser",
  "    StrCpy $installMode CurrentUser",
  "    SetShellVarContext current",
  "",
  "    # сhecks registry for previous installation path",
  "    ReadRegStr $perUserInstallationFolder HKCU \"${INSTALL_REGISTRY_KEY}\" InstallLocation",
  "    ${if} $perUserInstallationFolder != \"\"",
  "      StrCpy $INSTDIR $perUserInstallationFolder",
  "    ${else}",
]
const unsafe = [
  "      StrCpy $0 \"$LocalAppData\\Programs\"",
  "      System::Store S",
  "      # Win7 has a per-user programfiles known folder and this can be a non-default location",
  "      System::Call 'SHELL32::SHGetKnownFolderPath(g \"${FOLDERID_UserProgramFiles}\", i ${KF_FLAG_CREATE}, p 0, *p .r2)i.r1'",
  "      ${If} $1 == 0",
  "        System::Call '*$2(&w${NSIS_MAX_STRLEN} .s)'",
  "        StrCpy $0 $1",
  "        System::Call 'OLE32::CoTaskMemFree(p r2)'",
  "      ${endif}",
  "      System::Store L",
  "      StrCpy $INSTDIR \"$0\\${APP_FILENAME}\"",
]
const suffix = [
  "    ${endif}",
  "",
  "    # allow /D switch to override installation path https://github.com/electron-userland/electron-builder/issues/1551",
  "    ${StdUtils.GetParameter} $R0 \"D\" \"\"",
  "    ${If} $R0 != \"\"",
  "      StrCpy $INSTDIR $R0",
  "    ${endif}",
  "",
  "  !macroend",
]
const safe = '      StrCpy $INSTDIR "$LOCALAPPDATA\\Programs\\${APP_FILENAME}"'
const template = (body, eol = '\n') => [...prefix, ...body, ...suffix].join(eol)

test('只替换首次安装分支，保留已有目录、/D 覆盖和换行符', () => {
  for (const eol of ['\n', '\r\n']) {
    const result = patchMultiUserNsh(template(unsafe, eol))
    assert.equal(result, template([safe], eol))
    assert.ok(!result.includes('&w${NSIS_MAX_STRLEN}'))
  }
})

test('重复执行不改变已修复模板', () => {
  const patched = patchMultiUserNsh(template(unsafe))
  assert.equal(patchMultiUserNsh(patched), patched)
})

test('未知模板、宏名变化或分支变化均阻止构建', () => {
  for (const source of ['', template([safe]).replace('setInstallModePerUser', 'other'),
    template(unsafe).replace('SHGetKnownFolderPath', 'Changed')]) {
    assert.throws(() => patchMultiUserNsh(source), /无法识别/)
  }
})

test('目标分支外仍有危险读取时阻止构建', () => {
  assert.throws(() => patchMultiUserNsh(template(unsafe) + '\n&w${NSIS_MAX_STRLEN}'), /仍含/)
})
