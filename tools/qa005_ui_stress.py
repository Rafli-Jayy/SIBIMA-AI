"""Run bounded QA005 UI stress using virtual terminal and synthetic fixtures only."""
from pathlib import Path
import os
import sys
import unittest

ROOT=Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0,str(ROOT))
if str(ROOT/'tests') not in sys.path:
    sys.path.insert(0,str(ROOT/'tests'))


def main():
    print('QA005 UI STRESS · terminal virtual · data sintetis · tanpa PostgreSQL/API/SMTP',flush=True)
    os.environ['SIBIMA_NO_REALTIME']='1'
    suite=unittest.defaultTestLoader.discover(str(ROOT/'tests'),pattern='test_qa005_ui_stress.py')
    result=unittest.TextTestRunner(verbosity=2,stream=sys.stdout).run(suite)
    failed=len(result.failures)
    errors=len(result.errors)
    skipped=len(result.skipped)
    passed=result.testsRun-failed-errors-skipped
    print(f'Ringkasan QA005: {passed} LULUS, {failed} TEMUAN, {errors} ERROR, {skipped} SKIP')
    print('Catatan: waktu render/refresh pada terminal virtual, bukan latensi render terminal Windows atau transaksi live.')
    return int(not result.wasSuccessful() or bool(skipped) or result.testsRun==0)


if __name__=='__main__':
    raise SystemExit(main())
