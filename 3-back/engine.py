# 文本导入、证据检索和差异核对
import csv
import hashlib
import io
import json
import math
import re
import subprocess
import sys
import tempfile
import unicodedata
import zipfile
from collections import Counter
from datetime import datetime
from pathlib import Path
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / '1-template' / 'original'

# 统一使用本机时区，报告时间和记录时间保持一致。
def get_local_time():
    return datetime.now().astimezone().isoformat(timespec='seconds')


# 按文件类型读取正文，遇到不支持的格式就明确报错。
def read_source_text(name, raw):
    ext = Path(name).suffix.lower()
    # 文件大小先卡住，避免解压时占用太多内存。
    if len(raw) > 8 * 1024 * 1024:
        raise ValueError('单个文件不能超过 8 MB')
    if ext in ('.docx', '.xlsx', '.pptx'):
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            if sum(x.file_size for x in z.infolist()) > 60 * 1024 * 1024:
                raise ValueError('解压后文件过大')
            if ext == '.docx':
                names = ['word/document.xml']
            elif ext == '.pptx':
                names = sorted(x for x in z.namelist() if re.fullmatch(r'ppt/slides/slide\d+\.xml', x))
            else:
                names = sorted(x for x in z.namelist() if re.fullmatch(r'xl/worksheets/sheet\d+\.xml', x))
            shared = []
            if 'xl/sharedStrings.xml' in z.namelist():
                shared = [''.join(t.text or '' for t in si.iter() if t.tag.endswith('}t')) for si in ET.fromstring(z.read('xl/sharedStrings.xml'))]
            lines = []
            for n in names:
                tree = ET.fromstring(z.read(n))
                if ext == '.xlsx':
                    for row in (e for e in tree.iter() if e.tag.endswith('}row')):
                        cells = []
                        for cell in row:
                            v = next((e.text for e in cell if e.tag.endswith('}v')), None)
                            if cell.get('t') == 's' and v is not None:
                                v = shared[int(v)]
                            if cell.get('t') == 'inlineStr':
                                v = ''.join(e.text or '' for e in cell.iter() if e.tag.endswith('}t'))
                            cells.append(v or '')
                        lines.append(' | '.join(cells))
                else:
                    for p in (e for e in tree.iter() if e.tag.endswith('}p')):
                        lines.append(''.join(e.text or '' for e in p.iter() if e.tag.endswith('}t')))
            return '\n'.join(lines)
    if ext == '.pdf':
        try:
            from pypdf import PdfReader
        except ImportError:
            raise ValueError('PDF 需要安装 pypdf，或先转换为 TXT')
        return '\n'.join(page.extract_text() or '' for page in PdfReader(io.BytesIO(raw)).pages)
    if ext not in ('.txt', '.md', '.csv', '.json', '.html', '.htm', '.log', '.tsv'):
        raise ValueError('不支持该文件格式')
    # 有些 Windows 文本是 GB 编码，UTF-8 失败后再试一次。
    for coding in ('utf-8-sig', 'gb18030'):
        try:
            text = raw.decode(coding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ValueError('无法识别文件编码')
    if ext in ('.html', '.htm'):
        from html.parser import HTMLParser
        class Reader(HTMLParser):
            def __init__(self):
                super().__init__()
                self.parts = []
                self.hide = 0
            def handle_starttag(self, tag, attrs):
                if tag in ('script', 'style'):
                    self.hide += 1
                if tag in ('p', 'div', 'br', 'tr', 'li', 'h1', 'h2'):
                    self.parts.append('\n')
            def handle_endtag(self, tag):
                if tag in ('script', 'style'):
                    self.hide = max(0, self.hide - 1)
            def handle_data(self, data):
                if not self.hide:
                    self.parts.append(data)
        parser = Reader()
        parser.feed(text)
        text = ''.join(parser.parts)
    return text


# 先把空白和常见符号收拾一下，后面检索更稳。
def clean_text(text):
    text = unicodedata.normalize('NFKC', text)
    return re.sub(r'[^\S\n]+', ' ', text).strip()

# 检索词先做基础切分，常见停用词在这里过滤。
def split_words(text):
    words = re.findall(r'[a-z0-9]+|[\u4e00-\u9fff]+', text.lower())
    result = []
    for word in words:
        if re.fullmatch(r'[\u4e00-\u9fff]+', word):
            result.extend(word[i:i+2] for i in range(max(1, len(word)-1)))
        else:
            result.append(word)
    return result


def expand_query(query):
    groups = [('日期', '时间', '发布日期', '截止日期'), ('人数', '参与人数', '人员数量'), ('费用', '金额', '成本', '预算'), ('是否', '允许', '禁止'), ('数量', '总数', '规模')]
    words = list(dict.fromkeys(split_words(query)))
    extra = [x for group in groups if any(x in query for x in group) for x in group if x not in query]
    return {'terms': words, 'expanded_terms': extra, 'subquestions': [x.strip() for x in re.split(r'[？?；;]', query) if x.strip()]}

# 用内容指纹识别重复材料，不依赖文件名。
def make_fingerprint(text):
    return hashlib.sha256(clean_text(text).encode('utf-8')).hexdigest()


def split_into_chunks(sources):
    chunks = []
    for s in sources:
        lines = clean_text(s['text']).splitlines()
        for no, line in enumerate(lines, 1):
            for offset in range(0, len(line), 550):
                part = line[offset:offset+550].strip()
                if part:
                    chunks.append({'chunk_id': f"S{s['id']}-L{no}-{offset//550+1}", 'source_id': str(s['id']), 'source_title': s['title'], 'locator': f'第{no}行', 'text': part, 'fingerprint': make_fingerprint(part)})
    return chunks


def find_evidence(query, chunks, top_k):
    # BM25 召回后按覆盖率及完整短语重排。
    q = expand_query(query)
    terms = set(q['terms'])
    more = set(t for x in q['expanded_terms'] for t in split_words(x)) - terms
    docs = [Counter(split_words(c['text'])) for c in chunks]
    avg = sum(sum(d.values()) for d in docs) / max(1, len(docs)) or 1
    df = Counter(t for d in docs for t in d)
    ranked = []
    for c, d in zip(chunks, docs):
        n = sum(d.values())
        score = 0.0
        for t in terms | more:
            f = d[t]
            if f:
                score += (1 if t in terms else .35) * math.log(1+(len(docs)-df[t]+.5)/(df[t]+.5)) * f*2.2/(f+1.2*(.25+.75*n/avg))
        cover = len(terms & d.keys()) / max(1, len(terms))
        if score > 0:
            ranked.append(dict(c, bm25=round(score, 4), score=round(.6*score/(1+score)+.3*cover+.1*(query in c['text']), 4)))
    ranked.sort(key=lambda c: (-c['score'], c['chunk_id']))
    seen = {}
    evidence = []
    duplicates = []
    for c in ranked:
        key = c['fingerprint']
        if key in seen:
            duplicates.append({'kept': seen[key]['chunk_id'], 'duplicate': c['chunk_id'], 'source': c['source_title']})
        else:
            seen[key] = c
            evidence.append(c)
    return evidence[:top_k], duplicates, q


DATE = re.compile(r'(?:20\d{2})[年./-]\d{1,2}[月./-]\d{1,2}日?')
NUMBER = re.compile(r'(-?\d+(?:\.\d+)?)\s*(万元|亿元|元|人|个|台|件|%|天|小时|吨|公里|平方米)')
POLAR = re.compile(r'不允许|不得|禁止|不通过|未通过|未批准|不合格|不支持|允许|通过|批准|合格|支持')


# 把文本里的数字和日期整理成可比较的线索。
def extract_claims(item):
    # 只把相近主题的不同来源作为候选冲突，不直接判定真假。
    text = item['text']
    out = []
    for kind, pat in [('日期', DATE), ('数值', NUMBER), ('肯否', POLAR)]:
        for m in pat.finditer(text):
            value = m.group()
            if kind == '日期':
                value = '-'.join(str(int(x)) for x in re.findall(r'\d+', value))
            elif kind == '数值':
                value = str(float(m.group(1))) + m.group(2)
            elif kind == '肯否':
                value = '否' if value.startswith(('不', '未', '禁')) else '是'
            subject = text[max(0,m.start()-32):m.start()].strip(' ：:，,。；;为是')
            out.append((kind, value, subject, m.group(2) if kind == '数值' else ''))
    return out


# 这里只列出可能不一致的内容，结论留给人工复核。
def find_conflicts(evidence):
    conflicts = []
    for i, a in enumerate(evidence):
        for b in evidence[i+1:]:
            if a['source_id'] == b['source_id']:
                continue
            for ka, va, sa, ua in extract_claims(a):
                for kb, vb, sb, ub in extract_claims(b):
                    if ka != kb or va == vb or ua != ub or not sa or not sb:
                        continue
                    ta, tb = set(split_words(sa)), set(split_words(sb))
                    overlap = len(ta & tb)/max(1,min(len(ta),len(tb)))
                    if overlap < .55:
                        continue
                    conflicts.append({
                        'conflict_id': f'C{len(conflicts)+1:03}',
                        'kind': ka,
                        'subject': sa + ' / ' + sb,
                        'left': dict(a, quote=a['text'], value=va),
                        'right': dict(b, quote=b['text'], value=vb),
                        'severity': round(overlap, 2),
                        'explanation': '相似主题存在不同表述，需人工核对时间、统计口径及来源。',
                        'status': '待复核',
                        'note': ''
                    })
                    if len(conflicts) >= 200:
                        return conflicts
    return conflicts

def run_local_analysis(query, sources, top_k):
    chunks = split_into_chunks(sources)
    evidence, duplicates, expansion = find_evidence(query, chunks, top_k)
    conflicts = find_conflicts(evidence)
    coverage = len(set(e['source_id'] for e in evidence))/max(1,len(sources))
    relevance = sum(e['score'] for e in evidence)/max(1,len(evidence))
    # 分数用于描述检索质量，而不是判断事实为真的概率。
    vals = [
        ('来源接入', min(1, len(sources) / 3)),
        ('规范化', sum(bool(s['text'].strip()) for s in sources) / max(1, len(sources))),
        ('查询意图', min(1, len(query) / 12)),
        ('查询扩展', min(1, len(expansion['terms']) / 8)),
        ('检索', relevance),
        ('重排', relevance),
        ('抽取', min(1, len(evidence) / 8)),
        ('去重', 1 if evidence else 0),
        ('矛盾', 1 if len(sources) > 1 and evidence else 0),
        ('融合', coverage),
        ('引用', 1 if evidence else 0),
        ('质量安全', 1 if sources else 0)
    ]
    metrics = [
        {
            'id': f'B{i+1:02}',
            'name': name,
            'category_zh': name,
            'score': round(value * 100, 2),
            'weight': 1
        }
        for i, (name, value) in enumerate(vals)
    ]
    gaps = []
    if len(sources)<2:
        gaps.append('来源不足，无法充分交叉核验。')
    if not evidence:
        gaps.append('未检索到相关证据，请调整查询或补充材料。')
    if conflicts:
        gaps.append('存在候选差异，尚未人工复核。')
    return {
        'engine': '基础本地分析（12项概览指标）',
        'query': query,
        'generated_at': get_local_time(),
        'sources': [
            {key: value for key, value in source.items() if key != 'text'}
            for source in sources
        ],
        'evidence': evidence,
        'conflicts': conflicts,
        'duplicates': duplicates,
        'expansion': expansion,
        'metrics': metrics,
        'overall_score': round(
            sum(metric['score'] for metric in metrics) / len(metrics), 2
        ),
        'confidence_label': '需人工核验',
        'summary': {
            'source_count': len(sources),
            'chunk_count': len(chunks),
            'operator_count': 12
        },
        'gaps': gaps,
        'warnings': []
    }

def is_original_engine_ready():
    return (SOURCE/'scripts/entrypoints/run_research.py').is_file() and (SOURCE/'references/metrics/参考指标配置.xlsx').is_file()


# 根据用户选择的引擎执行一次完整分析。
def run_analysis(query, sources, top_k, mode='local', urls=None):
    if mode == 'local':
        if urls:
            raise ValueError('网页接入需要原版完整引擎')
        return run_local_analysis(query, sources, top_k)
    if not is_original_engine_ready():
        raise ValueError('请先运行 1-template 中的原版同步脚本')
    # 原版通过独立进程调用，原文件不做任何修改。
    with tempfile.TemporaryDirectory() as folder:
        base = Path(folder)
        out = base/'out'
        cmd = [sys.executable, str(SOURCE/'scripts/entrypoints/run_research.py'), '--query', query, '--output', str(out), '--top-k', str(top_k)]
        for s in sources:
            title = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', Path(s['title']).stem[:80])
            p = base/f"S{s['id']}_{title}.txt"
            p.write_text(s['text'], encoding='utf-8')
            cmd.extend(['--sources', str(p)])
        for url in urls or []:
            cmd.extend(['--url', url])
        result = subprocess.run(cmd, capture_output=True, encoding='utf-8', errors='replace', timeout=180)
        if result.returncode:
            raise ValueError('原版分析失败：'+result.stderr[-1200:])
        payload = json.loads((out/'report.json').read_text(encoding='utf-8'))
        payload['engine'] = '仓库原版指标引擎'
        for c in payload['conflicts']:
            c.update(status='待复核', note='')
        payload['duplicates'] = []
        return payload
