import asyncio
from datetime import date
import json
import math
from pathlib import Path
import re
import shutil
import tempfile
import unittest
from unittest.mock import AsyncMock, patch
from zipfile import ZipFile
from io import BytesIO
import xml.etree.ElementTree as ET

import httpx

from app.core.config import settings
from app.main import app
from app.services import scrapbook

SVG = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 640"><defs><linearGradient id="same-paint"><stop offset="0" stop-color="#597658"/><stop offset="1" stop-color="#ced8b4"/></linearGradient></defs><g id="artwork"><circle cx="320" cy="320" r="220" fill="url(#same-paint)"/></g></svg>'


class PaginationTests(unittest.TestCase):
    def test_long_text_and_stickers_continue_without_loss_or_overlap(self):
        text=('A quiet afternoon with familiar faces, a cup of tea, and a story worth keeping. ' * 140)
        pages=scrapbook.paginate('The little moments',text,13)
        self.assertGreater(len(pages),1)
        lines=[]
        stickers=[]
        for page in pages:
            for block in page['blocks']:
                self.assertLessEqual(block['y']+block['height'],scrapbook.BOTTOM)
                if block['type']=='text': lines.extend(block['lines'])
                else: stickers.extend(block['indices'])
            bounds=[]
            for block in page['blocks']:
                angle=math.radians(abs(block['rotation']))
                width=block['width']*math.cos(angle)+block['height']*math.sin(angle)
                height=block['height']*math.cos(angle)+block['width']*math.sin(angle)
                cx,cy=block['x']+block['width']/2,block['y']+block['height']/2
                box=(cx-width/2,cy-height/2,cx+width/2,cy+height/2)
                self.assertGreaterEqual(box[0],scrapbook.MARGIN)
                self.assertLessEqual(box[2],scrapbook.PAGE_W-scrapbook.MARGIN)
                self.assertLessEqual(box[3],scrapbook.BOTTOM)
                for prior in bounds:
                    self.assertFalse(box[0]<prior[2] and prior[0]<box[2] and box[1]<prior[3] and prior[1]<box[3])
                bounds.append(box)
        self.assertEqual(' '.join(lines).split(),text.split())
        self.assertEqual(stickers,list(range(13)))

    def test_long_unbroken_words_and_wide_characters_wrap(self):
        text='W'*600+'猫'*100
        lines=scrapbook.wrap_text(text,740)
        self.assertEqual(''.join(lines),text)
        self.assertTrue(all(scrapbook.text_width(line)<=740 for line in lines))

    def test_sticker_rows_do_not_interrupt_short_paragraphs(self):
        paragraph='A small memory can make an ordinary afternoon feel special. ' * 2
        pages=scrapbook.paginate('Little things',paragraph+'\n\n'+paragraph,3)
        chunks=[block['lines'] for page in pages for block in page['blocks'] if block['type']=='text']
        self.assertEqual(len(chunks),2)
        self.assertTrue(all(' '.join(chunk).split()==paragraph.split() for chunk in chunks))

    def test_handwritten_chinese_and_english_use_bundled_fonts(self):
        self.assertEqual(scrapbook._font(26).getname()[0],'Caveat')
        self.assertEqual(scrapbook._font(26,True).getname()[0],'LXGW WenKai')
        text='今天和小猫一起，记住这些快乐的小事。'*40
        pages=scrapbook.paginate('高兴的教授和小猫',text,2,'celebration')
        lines=[line for page in pages for block in page['blocks'] if block['type']=='text' for line in block['lines']]
        self.assertEqual(''.join(lines),text)
        self.assertTrue(all(scrapbook.text_width(line)<=312 for line in lines))

    def test_stickers_keep_their_silhouettes_in_every_theme(self):
        artwork=ET.fromstring(SVG)
        artwork.set('data-tape-x','0.2')
        artwork.set('data-tape-y','0.1')
        entry={'title':'Little things','text':'A memory to keep.','date':'2026-11-28','page_count':1,
               'stickers':[{'label':'A favorite sticker'},{'label':'Another little thing'}]}
        for theme in scrapbook.THEMES:
            with self.subTest(theme=theme):
                entry['theme']=theme
                layout=scrapbook.paginate(entry['title'],entry['text'],2,theme)[0]
                root=ET.fromstring(scrapbook.page_svg(entry,layout,0,[artwork,artwork]))
                groups=[node for node in root.iter() if node.get('data-piece')=='sticker']
                self.assertEqual(len(groups),2)
                self.assertEqual(sum(child.get('data-piece')=='tape' for group in groups for child in group),1)
                for group in groups:
                    children=list(group)
                    self.assertTrue(all(node.tag.rsplit('}',1)[-1] in {'svg','text'} or node.get('data-piece')=='tape' for node in children))
                    self.assertEqual(children[0].get('preserveAspectRatio'),'xMidYMid meet')
                    self.assertIsNone(children[0].get('clip-path'))
                writing=[node for node in root.iter() if node.get('data-piece')=='writing']
                self.assertTrue(writing)
                self.assertTrue(all(child.tag.rsplit('}',1)[-1]=='text' for group in writing for child in group))
                self.assertTrue(any(node.get('data-piece')=='paper-texture' for node in root.iter()))


class SavedScrapbookTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.previous_handwriting=settings.handwriting_mode
        settings.handwriting_mode="fonts"
        self.previous=settings.upload_dir
        settings.upload_dir=self.temp.name
        self.job_id='a'*32
        self.job=Path(self.temp.name)/'studio'/self.job_id
        self.job.mkdir(parents=True)
        for index in range(2): (self.job/f'sticker-{index}.svg').write_text(SVG)
        (self.job/'job.json').write_text(json.dumps({
            'id':self.job_id,'status':'done','result':{'objects':[
                {'label':'A familiar face','image_url':'/image-0.png'},
                {'label':'A favorite place','image_url':'/image-1.png'},
            ]},
        }))
        self.client=httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://local')

    async def asyncTearDown(self):
        await self.client.aclose()
        settings.upload_dir=self.previous
        settings.handwriting_mode=self.previous_handwriting
        self.temp.cleanup()

    async def test_create_render_paginate_and_reopen_without_ai_or_source_files(self):
        text=('An afternoon to remember, with little details that made the day feel special. '*55)+'\n\n<never executable> & always a memory.'
        payload={'title':'A little story & its places','text':text,'date':'2026-11-22',
                 'sticker_ids':[f'job:{self.job_id}:0',f'job:{self.job_id}:1']}
        with patch('app.services.bob_client.run_bob',new=AsyncMock()) as ai:
            response=await self.client.post('/api/v1/scrapbook/entries',json=payload)
            self.assertEqual(response.status_code,201,response.text)
            ai.assert_not_awaited()
        entry=response.json()
        self.assertGreater(entry['page_count'],1)
        self.assertEqual(entry['sticker_count'],2)
        all_ids=[]
        references=[]
        for page in entry['pages']:
            svg_response=await self.client.get(page['svg_url'])
            self.assertEqual(svg_response.status_code,200)
            root=ET.fromstring(svg_response.text)
            ids=[e.get('id') for e in root.iter() if e.get('id')]
            self.assertEqual(len(ids),len(set(ids)))
            for e in root.iter():
                self.assertFalse(e.tag.endswith('script'))
                for value in e.attrib.values(): references.extend(re.findall(r'url\(#([^)]*)\)',value))
            all_ids.extend(ids)
            png=await self.client.get(page['image_url'])
            self.assertTrue(png.content.startswith(b'\x89PNG'))
        self.assertTrue(set(references)<=set(all_ids))
        # The entry has its own sticker snapshots and completed page exports.
        shutil.rmtree(self.job)
        reopened=(await self.client.get('/api/v1/scrapbook/entries/'+entry['id'])).json()
        self.assertEqual(reopened['text'],text)
        self.assertEqual(reopened['page_count'],entry['page_count'])
        archive=await self.client.get(entry['download_url'])
        with ZipFile(BytesIO(archive.content)) as bundle:
            self.assertEqual(len([n for n in bundle.namelist() if n.endswith('.png')]),entry['page_count'])
            self.assertIn(text,bundle.read('entry.txt').decode())
        listing=(await self.client.get('/api/v1/scrapbook/entries')).json()
        self.assertEqual(listing[0]['id'],entry['id'])
        self.assertEqual((await self.client.get(entry['pages'][0]['image_url'])).status_code,200)
        copy_response=await self.client.post('/api/v1/scrapbook/entries/'+entry['id']+'/handmade')
        self.assertEqual(copy_response.status_code,201,copy_response.text)
        copied=copy_response.json()
        self.assertNotEqual(copied['id'],entry['id'])
        self.assertEqual(copied['text'],text)
        self.assertEqual(copied['sticker_count'],2)
        self.assertEqual(copied['layout_style'],'handmade')
        svg=(await self.client.get(copied['pages'][0]['svg_url'])).text
        self.assertIn('selectable-text',svg)
        self.assertIn('<path',svg)
        edited=await self.client.post('/api/v1/scrapbook/entries',json={
            'title':'A new version','text':'Some revised words.','date':entry['date'],
            'sticker_ids':[item['id'] for item in entry['stickers']], 'source_entry_id':entry['id'],
            'handwriting':'fonts'})
        self.assertEqual(edited.status_code,201,edited.text)
        self.assertEqual(edited.json()['sticker_count'],2)
        self.assertEqual(edited.json()['text'],'Some revised words.')
        pdf=await self.client.get(edited.json()['pdf_url'])
        self.assertEqual(pdf.status_code,200)
        self.assertTrue(pdf.content.startswith(b'%PDF'))

    async def test_text_only_entry_and_validation(self):
        response=await self.client.post('/api/v1/scrapbook/entries',json={
            'title':'A quiet day','text':'Some stories only need words.','date':'2026-11-22','sticker_ids':[]})
        self.assertEqual(response.status_code,201,response.text)
        self.assertEqual(response.json()['page_count'],1)
        for payload in [
            {'text':'  ','sticker_ids':[]},
            {'text':'A memory','sticker_ids':['../../bobkey.txt']},
        ]:
            response=await self.client.post('/api/v1/scrapbook/entries',json={'date':'2026-11-22',**payload})
            self.assertEqual(response.status_code,400,response.text)
        response=await self.client.post('/api/v1/scrapbook/entries',json={'date':'2026-11-22','text':'unsafe\u0000text'})
        self.assertEqual(response.status_code,422)

    async def test_entries_saved_before_themes_still_open_and_list(self):
        entry_id='b'*32
        folder=Path(self.temp.name)/'scrapbook'/entry_id
        folder.mkdir(parents=True)
        saved={
            'id':entry_id,'title':'An earlier memory','text':'A familiar afternoon.',
            'date':'2026-11-22','created_at':'2026-11-22T12:00:00+00:00',
            'page_count':1,'sticker_count':0,'pages':[{'image_url':'/saved-page.png'}],
        }
        original=json.dumps(saved)
        (folder/'entry.json').write_text(original)
        reopened=await self.client.get('/api/v1/scrapbook/entries/'+entry_id)
        self.assertEqual(reopened.status_code,200)
        self.assertEqual(reopened.json()['theme'],'minimal')
        self.assertEqual(reopened.json()['text'],saved['text'])
        listing=await self.client.get('/api/v1/scrapbook/entries')
        self.assertEqual(listing.status_code,200)
        self.assertEqual(listing.json()[0]['theme_label'],'Minimal')
        self.assertEqual((folder/'entry.json').read_text(),original)

    async def test_each_page_style_renders_and_persists(self):
        for theme,details in scrapbook.THEMES.items():
            with self.subTest(theme=theme):
                response=await self.client.post('/api/v1/scrapbook/entries',json={
                    'title':'A little memory','text':'An afternoon worth keeping.',
                    'date':'2026-11-23','sticker_ids':[f'job:{self.job_id}:0'],'theme':theme,
                })
                self.assertEqual(response.status_code,201,response.text)
                entry=response.json()
                self.assertEqual(entry['theme'],theme)
                self.assertEqual(entry['theme_label'],details['label'])
                for page in entry['pages']:
                    png=await self.client.get(page['image_url'])
                    self.assertTrue(png.content.startswith(b'\x89PNG'))
                    svg=await self.client.get(page['svg_url'])
                    self.assertIn(details['paper'],svg.text)
                    for block in page['layout']['blocks']:
                        self.assertLessEqual(block['y']+block['height'],scrapbook.BOTTOM)
                reopened=(await self.client.get('/api/v1/scrapbook/entries/'+entry['id'])).json()
                self.assertEqual(reopened['theme'],theme)

    async def test_bob_writing_draft_and_personal_samples(self):
        reply={'title':'A rainy Sunday','narrative':'We shared warm noodles while the rain fell.'}
        with patch.object(type(settings),'read_bob_key',return_value='test-key'), \
             patch('app.api.v1.scrapbook.cli_path',return_value='/test/bob'), \
             patch('app.services.scrapbook_writer.run_bob',new=AsyncMock(return_value=(reply,{}))) as provider:
            for style in ['simple','detailed','literary','li_bai','hemingway','personal']:
                with self.subTest(style=style):
                    samples=['A quiet morning. Tea by the window.'] if style=='personal' else []
                    response=await self.client.post('/api/v1/scrapbook/draft',json={
                        'phrase':'Sunday rain, warm noodles','style':style,'samples':samples,'provider':'bob',
                        'date':'2026-11-23','sticker_labels':['Noodles'],
                    })
                    self.assertEqual(response.status_code,200,response.text)
                    self.assertEqual(response.json(),{'title':reply['title'],'text':reply['narrative']})
                    self.assertFalse(provider.await_args.kwargs['images'])
            self.assertEqual(provider.await_count,6)
            invalid=await self.client.post('/api/v1/scrapbook/draft',json={
                'phrase':'Sunday rain','style':'personal','samples':[],'provider':'bob',
            })
            self.assertEqual(invalid.status_code,400)
            self.assertEqual(provider.await_count,6)
        self.assertEqual((await self.client.get('/api/v1/scrapbook/entries')).json(),[])

    async def test_catalog_and_file_route_do_not_accept_user_paths(self):
        catalog=(await self.client.get('/api/v1/scrapbook/stickers')).json()
        self.assertIn(f'job:{self.job_id}:0',[item['id'] for item in catalog])
        self.assertEqual((await self.client.get('/api/v1/scrapbook/entries/'+self.job_id+'/files/bobkey.txt')).status_code,404)
        self.assertEqual((await self.client.get('/api/v1/scrapbook/entries/not-a-real-id')).status_code,404)


if __name__=='__main__': unittest.main()
