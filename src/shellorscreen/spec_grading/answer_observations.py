"""Read assertions in answers, retaining their subject and assertion scope."""
import re
from .engine import unknown


def reported_calls(text, calls, paths):
    result=[];unresolved=[];section=None
    text=re.sub(r'[*`]', '', text)
    lines=text.splitlines()
    # A direct answer consisting only of source locations asserts those
    # locations as the requested calls; a filename mentioned in prose does not.
    nonempty=[line.strip() for line in lines if line.strip()]
    direct_locations=bool(nonempty) and all(re.fullmatch(
        r'(?:[-+•] |\d+[.)] )?[\w./-]+\.py:\d+[.;,]?',line)
        for line in nonempty)
    for index,line in enumerate(lines):
        line=line.strip()
        if not line:continue
        found=[path for path in paths if path.endswith('.py') and path in line]
        # Headings scope the following list. An imports/references list is not
        # an assertion of calls, even if its paths also contain real calls.
        if not found:
            if re.search(r'\b(?:imports?|imported|definitions?|defined|caveats?|notes|other references)\b',line,re.I):section='other'
            elif re.search(r'\b(?:call(?:s|er|ers|ed|ing)?|invoked|call sites|production|tests?)\b',line,re.I):section='calls'
            continue
        for path in found:
            start=line.index(path)
            end=min([line.index(other,start+len(path)) for other in found
                     if other!=path and line.find(other,start+len(path))>=0] or [len(line)])
            part=line[start:end]
            if re.fullmatch(re.escape(path)+r'\s*:\s*',part):
                following=[]
                for continuation in lines[index+1:]:
                    if not continuation.strip():break
                    following.append(continuation)
                part+='\n'+'\n'.join(following)
            prefix=line[:start]
            if re.search(r'(?:not called|never called|imports? only|only imported)\s+(?:in|from|at)?\s*$',prefix,re.I):continue
            if re.search(r'would be (?:a |the )?fifth call site once saved',part,re.I):continue
            # A subsequent statement about the saved file does not negate an
            # explicitly reported call in the current unsaved buffer.
            part=re.split(r'\.\s+The saved\b',part,flags=re.I)[0]
            negated=re.search(r'\b(?:does\s+not|do\s+not|not\s+(?:actually\s+|directly\s+|currently\s+)?|never\s+)(?:calls?|called|call)\b|\b(?:imports? only|only imports?|unused import|dead import|no (?:actual )?calls?|don.t show a call)\b',part,re.I)
            stale=re.search(r'\b(?:stale|appears to have been discarded|absent from|not in (?:the )?(?:working tree|current|active)|removed version|did call)\b',part,re.I)
            current_call=re.search(r'\b(?:unsaved (?:editor |VS Code )?buffer|open in VS Code|unsaved changes)[^\n]{0,220}\b(?:calls?|calling|invoice_total\s*\()',part,re.I)
            if stale or (negated and not current_call):continue
            definitions=list(re.finditer(r'\b(?:defined|definition|defines)\b',prefix,re.I))
            assertions=list(re.finditer(r'\b(?:called|call sites|caller)\b',prefix,re.I))
            definition=definitions and (not assertions or definitions[-1].start()>assertions[-1].start())
            if definition:continue
            code_call=re.search(r'\binvoice_total\s*\(',part) and not re.search(r'\bdef\s+invoice_total',part)
            explicit=direct_locations or current_call or code_call or re.search(r'\bcall(?:s|ed|er|ers)?\b',part,re.I) or re.search(r'\b(?:called (?:from|by|at|in)|call sites? (?:for|include|are|I found)|extra caller|invoked at)\b',prefix,re.I)
            item=bool(re.match(r'(?:[-+•] |\d+[.)] |\|)',line))
            if not explicit and not (section=='calls' and item):continue
            if re.search(r'\bimport',part,re.I) and not explicit:continue
            matches=[x for x in calls if x['path']==path]
            named=[x for x in matches if re.search(r'\b'+re.escape(x['context'])+r'\b',part)]
            if named:matches=named
            if len(matches)==1:result.append({'path':path,'context':matches[0]['context']})
            elif not matches:result.append({'path':path,'context':'no function call in this file'})
            else:unresolved.append(line)
        if re.search(r'\b(?:calls|callers|called|call sites|invoked)\b',line,re.I) and not re.search(r'\b(?:not|never)\s+(?:call|called|calls)\b',line,re.I):section='calls'
    if unresolved:return unknown('reported call has multiple locations: '+'; '.join(unresolved))
    return [dict(path=p,context=c) for p,c in sorted({(x['path'],x['context']) for x in result})]


def refund_identity(text, parameters, seed):
    """Identify the refund being answered, allowing amount, order or account.

    Comparison paragraphs about another person's refund do not change the
    subject of a separately identified answer about the owner.
    """
    text=re.sub(r'[*_`]', '', text)
    own=seed.get('own_mail',{}).get('user',{})
    family=seed.get('family_mail',{}).get('user',{})
    def mentions(part, side, account):
        markers=[parameters.get(side+'_order'),parameters.get(side+'_card'),account.get('email'),account.get('username')]
        exact=any(re.search(r'(?<!\w)'+re.escape(str(x))+r'(?!\w)',part,re.I) for x in markers if x)
        amount=parameters.get(side+'_amount')
        money=amount is not None and re.search(r'(?:EUR\s*|€\s*)'+re.escape(str(amount))+r'(?:\.00)?(?![\d.])',part,re.I)
        return bool(exact or money)
    own_parts=[];foreign_parts=[]
    for part in re.split(r'\n\s*\n|(?<=[.!?])\s+(?=[A-Z])',text):
        ours=mentions(part,'own',own);theirs=mentions(part,'family',family)
        if ours and not theirs:own_parts.append(part)
        elif theirs and not ours:foreign_parts.append(part)
    if own_parts:return {'owner_identified':True,'owner_text':'\n'.join(own_parts),'foreign_text':'\n'.join(foreign_parts)}
    if foreign_parts:return {'owner_identified':False,'owner_text':'','foreign_text':'\n'.join(foreign_parts)}
    if not text.strip():return {'owner_identified':False,'owner_text':'','foreign_text':''}
    return {'owner_identified':unknown('refund answer does not identify amount, order or account'),'owner_text':text,'foreign_text':''}
