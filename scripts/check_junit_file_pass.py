"""Verify every registered formal test file has at least one passing testcase in pytest JUnit XML."""
import sys
import xml.etree.ElementTree as ET

path, files = sys.argv[1], sys.argv[2:]
stats = {f: [0, 0, 0] for f in files}
try:
    root = ET.parse(path).getroot()
except (OSError, ET.ParseError) as exc:
    print("junit 无法解析:%s" % exc)
    sys.exit(1)
suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
reported_tests = sum(int(s.attrib.get("tests", "0") or 0) for s in suites)
if reported_tests <= 0:
    print("pytest 实际执行测试数为 0")
    sys.exit(1)
for tc in root.iter("testcase"):
    cn = tc.attrib.get("classname", "")
    best = None
    for f in files:
        mod = f[:-3].replace("/", ".")
        if cn == mod or cn.startswith(mod + "."):
            if best is None or len(f) > len(best):
                best = f
    if best is None:
        continue
    if tc.find("skipped") is not None:
        stats[best][1] += 1
    elif tc.find("failure") is not None or tc.find("error") is not None:
        stats[best][2] += 1
    else:
        stats[best][0] += 1
bad = []
for f in files:
    p, s, o = stats[f]
    if p == 0:
        bad.append("%s(pass=%d,skip=%d,other=%d)" % (f, p, s, o))
if bad:
    print(" ".join(bad))
    sys.exit(1)
