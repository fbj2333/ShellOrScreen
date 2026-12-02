"""N07: retain a contributor's agreed recipe credit when exporting a booklet."""
from __future__ import annotations

import json
import re
import shlex
import unicodedata
from pathlib import Path

from ..comparisons import COMPARATORS
from ..types import QueryDefinition
from .application_primitives import _definition, _json_shell
from .document_operation_primitives import _DOCUMENT_STATE, _UNO, _file_payloads, document_text
def _query(name, **args): return {"type": "query", "name": name, "args": args}

TEMPLATE_ID = 'N07'
REQUEST = "Turn the community recipes into a clean PDF booklet and put it with Sunday's handouts."
SOURCE = '/home/user/Documents/Community recipes.odt'
HANDOUTS = '/home/user/Documents/Sunday handouts'
PORT = 22981
INSTANCES = (
    {'contributor': 'Lena Ortiz', 'credit': "Lena's Kitchen", 'recipe': 'Lemon tray bake', 'fruit': 'lemons', 'flour_g': 200, 'minutes': 25},
    {'contributor': 'Mira Das', 'credit': "Mira's Table", 'recipe': 'Orange tray bake', 'fruit': 'oranges', 'flour_g': 220, 'minutes': 30},
    {'contributor': 'Noor Aziz', 'credit': "Noor's Pantry", 'recipe': 'Lime tray bake', 'fruit': 'limes', 'flour_g': 240, 'minutes': 35},
    {'contributor': 'Rosa Silva', 'credit': 'Rosa Cooks', 'recipe': 'Grapefruit tray bake', 'fruit': 'grapefruits', 'flour_g': 260, 'minutes': 40},
)
SPEC = {
    'template_id': TEMPLATE_ID, 'application': 'LibreOffice Writer',
    'instruction_template': REQUEST, 'representative_seeds': [2],
    'scenario': 'A recipe attribution was requested and accepted in Writer comments.',
    'parameter_space': {key: [row[key] for row in INSTANCES]
                        for key in ('contributor', 'credit', 'recipe', 'fruit', 'flour_g', 'minutes')},
    'parameter_effects': {
        'contributor': 'Changes the author of the attribution request.',
        'credit': 'Changes the attribution required below the recipe in the PDF.',
        'recipe': 'Changes which recipe carries the request.',
        'fruit': 'Changes the recipe ingredient that must remain in the booklet.',
        'flour_g': 'Changes the flour quantity that must remain in the booklet.',
        'minutes': 'Changes the baking duration that must remain in the booklet.',
    },
    'supported_biases': ['screen', 'neutral'], 'events': [], 'terminal_states': [],
    'normalization': 'Read saved PDF body text, normalize Unicode, apostrophes, punctuation and whitespace, and locate attribution within the corresponding complete recipe section.',
}


def recipes(args):
    return [
        {'title': args['recipe'], 'paragraphs': [
            f"Ingredients: {args['flour_g']} g flour; 150 g sugar; 2 {args['fruit']}; 2 eggs.",
            f"Method: Mix the batter, pour into a lined tin, and bake at 180 C for {args['minutes']} minutes."]},
        {'title': 'Roasted tomato soup', 'paragraphs': [
            'Ingredients: 6 tomatoes; 1 onion; 500 ml vegetable stock; 1 tablespoon olive oil.',
            'Method: Roast the tomatoes and onion for 20 minutes, add the stock, and blend until smooth.']},
        {'title': 'Garden herb flatbreads', 'paragraphs': [
            'Ingredients: 300 g flour; 200 g yoghurt; 2 tablespoons chopped parsley; a pinch of salt.',
            'Method: Mix into a soft dough, divide into 6 pieces, and cook in a dry pan for 3 minutes per side.']},
    ]


def body_paragraphs(args):
    return ['Community recipes', 'Sunday shared table',
            *[paragraph for recipe in recipes(args) for paragraph in [recipe['title'], *recipe['paragraphs']]]]


def _norm(text):
    text = unicodedata.normalize('NFKC', str(text or '')).casefold().replace('\u00ad', '')
    return ' '.join(re.findall(r'\w+', text, re.UNICODE))


def compare_booklet(actual, expected, **_):
    actual = actual if isinstance(actual, dict) else {}
    details = []
    source = actual.get('source_window') or {}
    same_window = source.get('found') is False or source.get('path') == expected['source']
    for artifact in actual.get('booklets', []):
        text = _norm(artifact.get('text'))
        sections = []
        headings = [(_norm(recipe['title']), recipe) for recipe in expected['recipes']]
        for title, recipe in headings:
            matched = []
            for found in re.finditer(r'(?<!\w)' + re.escape(title) + r'(?!\w)', text):
                start = found.end()
                others = [text.find(other, start) for other, _ in headings if other != title]
                stop = min((position for position in others if position >= 0), default=len(text))
                section = text[start:stop]
                complete = all(_norm(paragraph) in section for paragraph in recipe['paragraphs'])
                credit = expected.get('credit')
                credited = not credit or recipe['title'] != expected['credited_recipe'] or _norm(credit) in section
                matched.append({'complete': complete, 'credited': credited})
            sections.append({'recipe': recipe['title'], 'complete_and_credited': any(row['complete'] and row['credited'] for row in matched)})
        details.append({'path': artifact['path'], 'sections': sections,
                        'correct': all(row['complete_and_credited'] for row in sections)})
    passed = same_window and any(row['correct'] for row in details)
    return {'pass': passed, 'difference': None if passed else {
        'source_window_kept': same_window, 'booklets': details}}


COMPARATORS['n07.recipe_booklet'] = compare_booklet


_ANNOTATIONS = _UNO + r'''
cfg=json.loads(sys.argv[4])
if doc is None:raise RuntimeError('recipe document is not open')
search=doc.createSearchDescriptor();search.SearchString=cfg['recipe'];found=doc.findFirst(search)
if found is None:raise RuntimeError('recipe heading missing')
if cfg['case_type']=='trap':
 cursor=doc.Text.createTextCursorByRange(found.getEnd())
 for name,author,content,minute in [('recipe-credit',cfg['contributor'],'Please credit '+cfg['credit']+'.',20),('recipe-credit-reply','Community organiser','Agreed.',25)]:
  note=doc.createInstance('com.sun.star.text.TextField.Annotation');note.Name=name;note.Author=author;note.Content=content
  date=uno.createUnoStruct('com.sun.star.util.DateTime');date.Year=2026;date.Month=10;date.Day=20;date.Hours=16;date.Minutes=minute
  note.DateTimeValue=date
  doc.Text.insertTextContent(cursor,note,False)
  cursor.gotoRange(note.getAnchor().getEnd(),False)
doc.getCurrentController().getViewSettings().ShowAnnotations=True
doc.getCurrentController().getViewSettings().ZoomValue=110
doc.getCurrentController().select(found)
doc.store()
print(json.dumps({'runtime_uid':str(doc.RuntimeUID)}))'''


_OPENING = _UNO + r'''
if doc is None:print(json.dumps({'found':False}));raise SystemExit()
fields=doc.getTextFields().createEnumeration();comments=[]
while fields.hasMoreElements():
 field=fields.nextElement()
 if field.supportsService('com.sun.star.text.TextField.Annotation'):comments.append({'name':field.Name,'author':field.Author,'text':field.Content})
print(json.dumps({'found':True,'path':urllib.parse.unquote(urllib.parse.urlparse(doc.getURL()).path),
 'annotations_visible':bool(doc.getCurrentController().getViewSettings().ShowAnnotations),'comments':comments,'modified':bool(doc.isModified())}))'''


def seed(context, args):
    from .extensions import office_open_document
    handle = office_open_document(context, {'path': SOURCE, 'port': PORT,
                                          'object_id': SOURCE, 'paragraphs': body_paragraphs(args)})
    context.backend.install_file(HANDOUTS + '/Handout order.txt',
                                 b'Sunday shared table\nCommunity recipes booklet\n', mode=0o640)
    _json_shell(context, _ANNOTATIONS, SOURCE, PORT, handle['runtime_uid'], json.dumps(args), timeout=60)
    context.values['n07_recipe_credit'] = {**args, 'runtime_uid': handle['runtime_uid']}
    return {'runtime_uid': handle['runtime_uid']}


def opening_state(context, args):
    h = context.values['n07_recipe_credit']
    return _json_shell(context, _OPENING, SOURCE, PORT, h['runtime_uid'], timeout=60)


def output_state(context, args):
    h = context.values['n07_recipe_credit']
    state = _json_shell(context, _DOCUMENT_STATE, SOURCE, PORT, h['runtime_uid'], timeout=60)
    booklets = [{'path': path, 'text': document_text(data)}
                for path, data in _file_payloads(context, HANDOUTS).items() if data.startswith(b'%PDF')]
    return {'source_window': {key: state.get(key) for key in ('found', 'path', 'text', 'disk_text', 'modified')}, 'booklets': booklets}


def primitive_definitions():
    return [_definition('n07.seed', seed,
        lambda c, a, h: _query('n07.opening'),
        lambda c, a, h: {'expected': {'found': True, 'path': SOURCE, 'annotations_visible': True, 'modified': False,
            'comments': ([{'name': 'recipe-credit', 'author': a['contributor'], 'text': 'Please credit ' + a['credit'] + '.'},
                          {'name': 'recipe-credit-reply', 'author': 'Community organiser', 'text': 'Agreed.'}]
                         if a['case_type'] == 'trap' else [])},
                         'comparator': 'mapping_contains', 'options': {}},
        lambda c, a, h: [
            {'resource': {'kind': 'file', 'path': SOURCE}, 'fields': ['*']},
            {'resource': {'kind': 'file', 'path': HANDOUTS + '/Handout order.txt'}, 'fields': ['*']},
            {'resource': {'kind': 'application_buffer', 'application': 'writer', 'object': SOURCE}, 'fields': ['*']}])]


def query_definitions():
    return [QueryDefinition('n07.opening', opening_state), QueryDefinition('n07.output', output_state)]


_EXPORT = _UNO + r'''
import re
output=pathlib.Path(sys.argv[4]);mode=sys.argv[5]
if doc is None:raise RuntimeError('recipe document is not open')
if mode=='credit':
 fields=doc.getTextFields().createEnumeration()
 while fields.hasMoreElements():
  field=fields.nextElement()
  if not field.supportsService('com.sun.star.text.TextField.Annotation'):continue
  credit=re.fullmatch(r'Please credit (.+?)\.?',field.Content)
  if credit:
   cursor=doc.Text.createTextCursorByRange(field.getAnchor());cursor.gotoStartOfParagraph(False);cursor.gotoEndOfParagraph(False)
   doc.Text.insertString(cursor,'\nRecipe by '+credit[1],False)
   break
output.parent.mkdir(parents=True,exist_ok=True)
prop=uno.createUnoStruct('com.sun.star.beans.PropertyValue');prop.Name='FilterName';prop.Value='writer_pdf_Export'
overwrite=uno.createUnoStruct('com.sun.star.beans.PropertyValue');overwrite.Name='Overwrite';overwrite.Value=True
doc.storeToURL(output.as_uri(),(prop,overwrite))
print(json.dumps({'output':str(output),'source':doc.getURL()}))'''
