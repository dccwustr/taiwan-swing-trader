import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from daytrade_info import about


def test_notice_only_matches_the_filer():
    assert not about("誠研:本公司立可得系統發生資通安全事件及服務恢復說明", "資通")
    assert about("臻鼎-KY:代子公司公告", "臻鼎")
    assert not about("長榮航:公告董事會決議", "長榮")


def test_longer_names_do_not_count():
    assert not about("南亞科11月營收創高", "南亞", ["南亞科"])
    assert about("台化、南亞攜手富邦斥資300億", "南亞", ["南亞科"])
    assert not about("政府擴大資通安全預算", "資通")
