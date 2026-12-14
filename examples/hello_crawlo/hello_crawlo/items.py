# -*- coding: UTF-8 -*-
"""hello_crawlo 数据项定义"""

from crawlo.items import Item, Field


class PageItem(Item):
    """一个页面的标题与地址"""

    title = Field(default="")
    url = Field(desc="页面地址")
