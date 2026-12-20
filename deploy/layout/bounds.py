"""Geometry-only candidates, caption ownership and bounded recovery."""

import re

from geometry import clamp

CAPTION = re.compile(r"^(?:fig(?:ure)?\.?|table|plate|그림|표|도표|도판)\s*[\[(]?\s*[A-Za-z]?\d+", re.I)
NOTE = re.compile(r"^(?:notes?|sources?|출처|주석|자료)\s*[:：]", re.I)
BODY_LABELS = frozenset(("table","chart","graph","picture","image","photo","photograph",
                         "diagram","map","formula","equation"))


def area(box):
    return max(0, box[2]-box[0])*max(0, box[3]-box[1])


def intersect(a,b):
    return (max(a[0],b[0]),max(a[1],b[1]),min(a[2],b[2]),min(a[3],b[3]))


def iou(a,b):
    shared=area(intersect(a,b))
    return shared/max(1e-12,area(a)+area(b)-shared)


def union(a,b):
    return (min(a[0],b[0]),min(a[1],b[1]),max(a[2],b[2]),max(a[3],b[3]))


def horizontal_overlap(a,b):
    return max(0,min(a[2],b[2])-max(a[0],b[0]))


def vertical_gap(a,b):
    return max(0,a[1]-b[3],b[1]-a[3])


def accepts_growth(body,current,extra,neighbors,cap):
    proposed=union(current,extra)
    if area(proposed) > area(body)*cap:
        return False
    if max(body[0]-proposed[0],proposed[2]-body[2]) > .055:
        return False
    if max(body[1]-proposed[1],proposed[3]-body[3]) > .090:
        return False
    for other in neighbors:
        introduced=area(intersect(proposed,other))-area(intersect(body,other))
        if introduced > min(area(other),area(body))*.06:
            return False
    return True


def normalized_raw(rows,width,height,model):
    output=[]
    for row in rows:
        if row["label"].lower() not in BODY_LABELS or row["score"] < .30:
            continue
        try:
            box=clamp(tuple(v/(width,height)[i%2] for i,v in enumerate(row["raw_bbox"])))
        except ValueError:
            continue
        if .00065 <= area(box) <= .78:
            output.append({"bbox":box,"score":float(row["score"]),"model":model})
    return deduplicate(output)


def deduplicate(items):
    selected=[]
    for x in sorted(items,key=lambda x:x["score"],reverse=True):
        if not any(iou(y["bbox"],x["bbox"])>=.65 for y in selected):
            selected.append(x)
    return selected


def merge_detectors(s,heron):
    stable=[x for x in s if x["score"]>=.50]
    supplemental=[x for x in heron if x["score"]>=.50 and
                  not any(iou(x["bbox"],y["bbox"])>=.50 for y in stable)]
    return deduplicate(stable+supplemental) or deduplicate(s+heron)


def caption_owners(boxes,lines):
    ownership={}
    for line in lines:
        if not CAPTION.match(line["text"]):
            continue
        extra=line["bbox"]
        options=[]
        for i,body in enumerate(boxes):
            if min(body[2]-body[0],extra[2]-extra[0]) <= 0:
                continue
            overlap=horizontal_overlap(extra,body)/min(body[2]-body[0],extra[2]-extra[0])
            edge=min(abs(extra[1]-body[3]),abs(extra[3]-body[1]))
            if edge<=.060 and overlap>=.45 and (extra[1]>=body[3]-.012 or extra[3]<=body[1]+.012):
                options.append((edge+.031*(1-overlap),i))
        options.sort()
        if options and (len(options)==1 or options[1][0]-options[0][0]>=.008):
            ownership.setdefault(options[0][1],[]).append(line)
    return ownership


def recover(bodies,lines,native,geometry=True):
    boxes=[row["bbox"] for row in bodies]
    assigned=caption_owners(boxes,lines)
    out=[]
    for i,row in enumerate(bodies):
        body=row["bbox"]
        others=[b for k,b in enumerate(boxes) if i!=k and iou(body,b)<.50]
        current=body
        support=[]
        anchors=[]

        if geometry:
            anchored=[x for x in native if
                      (shared:=area(intersect(body,x["bbox"])))>=.60*area(x["bbox"])
                      and (x["kind"]=="path" or shared>=.45*area(body))]
            for obj in sorted(anchored,key=lambda g: area(intersect(body,g["bbox"])),reverse=True)[:150]:
                if accepts_growth(body,current,obj["bbox"],others,1.62):
                    current=union(current,obj["bbox"])
                    anchors.append(obj["kind"])
            # Short native labels adjacent to the detected extent need an anchored drawing.
            if anchors.count("path")>=3:
                for line in lines:
                    b=line["bbox"]
                    if CAPTION.match(line["text"]) or NOTE.match(line["text"]) or len(line["text"])>44:
                        continue
                    overlap=horizontal_overlap(body,b)
                    vert=vertical_gap(body,b)
                    near_side=max(0,body[0]-b[2],b[0]-body[2])<=.012
                    side_straddles=b[2]>=body[0]-.012 and b[1]<body[3] and b[3]>body[1]
                    if ((overlap >= .65*(b[2]-b[0]) and vert<=.019)
                            or (near_side and side_straddles and b[2]-b[0]<=.032)):
                        if accepts_growth(body,current,b,others,1.7) and area(intersect(b,body))<.99*area(b):
                            current=union(current,b)
        captions=assigned.get(i,[])
        if len(captions)==1 and accepts_growth(body,current,captions[0]["bbox"],others,1.85):
            support.append(captions[0])
            current=union(current,captions[0]["bbox"])
            notes=[x for x in lines if NOTE.match(x["text"]) and x["bbox"][1]>=current[3]-.004
                   and vertical_gap(current,x["bbox"])<=.022
                   and horizontal_overlap(current,x["bbox"])>=.65*(x["bbox"][2]-x["bbox"][0])]
            if len(notes)==1 and accepts_growth(body,current,notes[0]["bbox"],others,1.92):
                support.append(notes[0])
                current=union(current,notes[0]["bbox"])
        edge_risk=min(current[0],current[1],1-current[2],1-current[3])<.008
        ownership_conflict=len(captions)>1 or (len(captions)==1 and not support)
        has_boundary=bool(support) or "image" in anchors
        precise=row["score"]>=.50 and has_boundary and not edge_risk and not ownership_conflict
        margin=.004 if precise else 0
        x0,y0,x1,y1=current
        padding=(x0-margin,y0-margin,x1+margin,y1+margin)
        if margin and accepts_growth(body,current,padding,others,1.97):
            current=clamp(padding)
        out.append({"bbox":current,"body_bbox":body,"detection_confidence":row["score"],
                    "detector":row["model"],"context":[r["text"] for r in support],
                    "context_boxes":[r["bbox"] for r in support],
                    "boundary_completeness":"supported_estimate" if precise else "unverified",
                    "review_status":"precise_crop" if precise else "full_page",
                    "boundary_evidence":{"images":anchors.count("image"),"paths":anchors.count("path"),
                                         "caption":bool(support),"edge_risk":edge_risk,
                                         "ownership_conflict":ownership_conflict}})
    return out


def route_heron(s,lines,native):
    strong=[x for x in s if x["score"]>=.50]
    if not strong:
        return True
    recovered=recover(strong,lines,native)
    missing=sum(CAPTION.match(x["text"]) is not None for x in lines) > sum(
        x["boundary_evidence"]["caption"] for x in recovered)
    return missing or not any(x["review_status"]=="precise_crop" for x in recovered)
