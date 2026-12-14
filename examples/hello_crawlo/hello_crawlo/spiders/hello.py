# -*- coding: UTF-8 -*-
"""
爬虫：hello

运行：crawlo run hello
目标是说明性的占位站点 example.com，只取页面标题；换成你自己的站点即可。
"""

from crawlo import Response, Spider

from ..items import PageItem


class HelloSpider(Spider):
    name = 'hello'
    allowed_domains = ['example.com']
    start_urls = ['https://example.com/']

    async def parse(self, response: Response):
        yield PageItem(
            title=response.xpath('//title/text()').get(default=''),
            url=response.url,
        )

