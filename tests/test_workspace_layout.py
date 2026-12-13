"""Browser checks for the fixed title bar and compact selection summary."""
import unittest

from tests.test_thumbnail_stability import ThumbnailStabilityTests as Fixture


class WorkspaceLayoutTests(unittest.TestCase):
    setUpClass = classmethod(Fixture.setUpClass.__func__)
    tearDownClass = classmethod(Fixture.tearDownClass.__func__)
    def setUp(self):
        Fixture.setUp(self)
        self.page.emulate_media(reduced_motion="reduce")
    tearDown = Fixture.tearDown

    def test_page_scroll_stays_below_header_without_content_above_tabs(self):
        self.page.evaluate("""()=>{
          customCards=Array.from({length:42},(_,n)=>({...customCards[0],id:String(60000+n)}));
          posterFocus('offer');renderCustomGrid();
        }""")
        for width,height in ((1250,900),(960,600)):
            self.page.set_viewport_size({'width':width,'height':height})
            self.page.locator('main').evaluate('e=>e.scrollTop=300')
            self.page.evaluate('()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))')
            header=self.page.locator('header').bounding_box()
            main=self.page.locator('main').bounding_box()
            tabs=self.page.locator('main>.tabs').bounding_box()
            self.assertEqual(header['y'],0)
            self.assertAlmostEqual(main['y'],header['height'],delta=1)
            self.assertAlmostEqual(tabs['y'],header['height'],delta=1)
            self.assertEqual(self.page.evaluate('document.body.scrollTop'),0)
            self.assertTrue(self.page.locator('main').evaluate('e=>e.scrollWidth<=e.clientWidth+1'))

    def test_selection_summary_fits_without_changing_height(self):
        self.page.locator('[data-tab="deals"]').click()
        self.page.locator('[data-subtab="selector"]').click()
        self.page.evaluate('pickerSearch()')
        for theme in ('dark','light'):
            self.page.evaluate('(t)=>document.documentElement.dataset.theme=t',theme)
            for width in (1250,960,375):
                self.page.set_viewport_size({'width':width,'height':900})
                self.page.evaluate('snipeSel.clear();renderSnipeStats()')
                bar=self.page.locator('.selection-summary')
                empty_height=bar.bounding_box()['height']
                self.assertTrue(self.page.locator('#snipeTotals').is_hidden())
                self.page.evaluate("snipeSel=new Set(['101','202','303']);renderSnipeStats()")
                self.assertEqual(self.page.locator('#snipeCount').inner_text(),'3')
                self.assertEqual(self.page.locator('#snipeTotV').inner_text(),'3.0k')
                self.assertEqual(self.page.locator('#snipeTotR').inner_text(),'2.7k')
                self.assertTrue(self.page.locator('#snipeTotals').is_visible())
                self.assertAlmostEqual(bar.bounding_box()['height'],empty_height,delta=1)
                self.assertTrue(bar.evaluate('e=>e.scrollWidth<=e.clientWidth+1'))
                clear=self.page.locator('#snipeClearBtn').bounding_box()
                bounds=bar.bounding_box()
                self.assertLessEqual(clear['x']+clear['width'],bounds['x']+bounds['width']+1)
                search_clear=self.page.locator('#snipeSearchClear').bounding_box()
                for dimension in ('width','height'):
                    self.assertAlmostEqual(clear[dimension],search_clear[dimension],delta=.1)
                metrics=self.page.locator('#snipeTotals').bounding_box()
                self.assertGreaterEqual(clear['x'],metrics['x']+metrics['width'])
                count=self.page.locator('.selection-count').bounding_box()
                self.assertAlmostEqual(count['x'],bounds['x'],delta=.1)
                self.assertLess(clear['x']-metrics['x']-metrics['width'],20)
                for selector in ('#snipeSearchClear','#snipeClearBtn'):
                    button=self.page.locator(selector).bounding_box()
                    icon=self.page.locator(selector+' svg').bounding_box()
                    self.assertAlmostEqual(button['x']+button['width']/2,icon['x']+icon['width']/2,delta=.1)
                    self.assertAlmostEqual(button['y']+button['height']/2,icon['y']+icon['height']/2,delta=.1)
                self.assertEqual(bar.evaluate('e=>getComputedStyle(e).fontSize'),
                                 self.page.locator('body').evaluate('e=>getComputedStyle(e).fontSize'))
                self.assertEqual(bar.evaluate('e=>getComputedStyle(e).fontFamily'),
                                 self.page.locator('body').evaluate('e=>getComputedStyle(e).fontFamily'))
                self.page.evaluate('flashPicker(true)')
                self.assertTrue(self.page.locator('#snipeSaved').is_hidden())
                self.assertEqual(self.page.locator('#snipeSaved').text_content(),'')



if __name__=='__main__':
    unittest.main()
