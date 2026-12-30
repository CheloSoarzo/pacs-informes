"""Orthanc simulado para probar la app de informes sin equipos ni Docker.

    python dev/mock_orthanc.py      (escucha en http://localhost:8042)

Solo implementa los endpoints que usa la app, con 3 estudios de ejemplo.
"""
import io
import math
import zipfile
from datetime import date, timedelta

from flask import Flask, Response, abort, jsonify, request
from PIL import Image, ImageDraw

app = Flask(__name__)
hoy = date.today()


def d(dias):
    return (hoy - timedelta(days=dias)).strftime("%Y%m%d")


ESTUDIOS = {
    "est-ct": dict(StudyInstanceUID="1.2.826.0.1.1", StudyDate=d(0), StudyTime="093012",
                   StudyDescription="TC CEREBRO SIN CONTRASTE", AccessionNumber="A1001",
                   InstitutionName="CENTRO NORTE", ReferringPhysicianName="ROJAS^CAROLINA",
                   paciente=dict(PatientName="PEREZ SOTO^JUAN ANDRES", PatientID="12.345.678-5",
                                 PatientBirthDate="19700312", PatientSex="M"),
                   series=[("CT", "Axial 5mm", 40), ("CT", "Coronal", 24)]),
    "est-us": dict(StudyInstanceUID="1.2.826.0.1.2", StudyDate=d(1), StudyTime="151500",
                   StudyDescription="ECOGRAFIA ABDOMINAL", AccessionNumber="A1002",
                   InstitutionName="CENTRO SUR", ReferringPhysicianName="",
                   paciente=dict(PatientName="GONZALEZ^MARIA JOSE", PatientID="9876543-2",
                                 PatientBirthDate="19881120", PatientSex="F"),
                   series=[("US", "Abdomen", 12)]),
    "est-rx": dict(StudyInstanceUID="1.2.826.0.1.3", StudyDate=d(3), StudyTime="110000",
                   StudyDescription="RX TORAX PA Y LAT", AccessionNumber="A1003",
                   InstitutionName="CENTRO NORTE", ReferringPhysicianName="MUÑOZ^PEDRO",
                   paciente=dict(PatientName="MUÑOZ^CATALINA", PatientID="21.111.222-K",
                                 PatientBirthDate="20230105", PatientSex="F"),
                   series=[("CR", "PA", 1), ("CR", "LAT", 1)]),
    "est-ct-previo": dict(StudyInstanceUID="1.2.826.0.1.4", StudyDate=d(200), StudyTime="080000",
                   StudyDescription="TC CEREBRO SIN CONTRASTE", AccessionNumber="A0900",
                   InstitutionName="CENTRO NORTE", ReferringPhysicianName="ROJAS^CAROLINA",
                   paciente=dict(PatientName="PEREZ SOTO^JUAN ANDRES", PatientID="12.345.678-5",
                                 PatientBirthDate="19700312", PatientSex="M"),
                   series=[("CT", "Axial 5mm", 10)]),
}

SERIES, INSTANCIAS = {}, {}
for eid, e in ESTUDIOS.items():
    e["series_ids"] = []
    for n, (mod, desc, cant) in enumerate(e["series"], 1):
        sid = f"{eid}-s{n}"
        e["series_ids"].append(sid)
        SERIES[sid] = dict(estudio=eid, Modality=mod, SeriesDescription=desc, SeriesNumber=str(n),
                           instancias=[f"{sid}-i{k}" for k in range(1, cant + 1)])
        for k, iid in enumerate(SERIES[sid]["instancias"], 1):
            INSTANCIAS[iid] = dict(serie=sid, estudio=eid, InstanceNumber=str(k), total=cant, mod=mod)


def pac_id(pid):
    import hashlib
    return hashlib.sha1(pid.encode()).hexdigest()[:12]


def estudios_de(pacid):
    return [k for k, e in ESTUDIOS.items() if pac_id(e["paciente"]["PatientID"]) == pacid]


def estudio_json(eid):
    e = ESTUDIOS[eid]
    tags = {k: v for k, v in e.items() if k[0].isupper()}
    mods = sorted({SERIES[s]["Modality"] for s in e["series_ids"]})
    return {"ID": eid, "Type": "Study", "MainDicomTags": tags, "ParentPatient": pac_id(e["paciente"]["PatientID"]),
            "PatientMainDicomTags": e["paciente"], "Series": e["series_ids"], "IsStable": e.get("estable", True),
            "RequestedTags": {"ModalitiesInStudy": "\\".join(mods)}}


def coincide(valor, patron):
    import fnmatch
    return fnmatch.fnmatch((valor or "").lower(), patron.lower())


@app.post("/tools/find")
def find():
    q = request.get_json()["Query"]
    out = []
    for eid, e in ESTUDIOS.items():
        ok = True
        if "StudyDate" in q:
            a, guion, b = q["StudyDate"].partition("-")
            b = b if guion else a        # sin guion es esa fecha exacta, como en Orthanc
            ok &= (not a or e["StudyDate"] >= a) and (not b or e["StudyDate"] <= b)
        if "PatientName" in q:
            ok &= coincide(e["paciente"]["PatientName"], q["PatientName"])
        if "PatientID" in q:
            ok &= coincide(e["paciente"]["PatientID"], q["PatientID"])
        if "ReferringPhysicianName" in q:
            ok &= coincide(e["ReferringPhysicianName"], q["ReferringPhysicianName"])
        if "AccessionNumber" in q:
            ok &= e["AccessionNumber"] == q["AccessionNumber"]
        if "ModalitiesInStudy" in q:
            pedidas = set(q["ModalitiesInStudy"].split("\\"))
            ok &= bool(pedidas & {SERIES[s]["Modality"] for s in e["series_ids"]})
        if ok:
            out.append(estudio_json(eid))
    return jsonify(out)


MODALIDADES = {}


@app.get("/modalities")
def modalidades():
    return jsonify(MODALIDADES if "expand" in request.args else list(MODALIDADES))


@app.put("/modalities/<nombre>")
def poner_modalidad(nombre):
    MODALIDADES[nombre] = request.get_json()
    return jsonify({})


@app.delete("/modalities/<nombre>")
def borrar_modalidad(nombre):
    if MODALIDADES.pop(nombre, None) is None:
        abort(404)
    return jsonify({})


@app.post("/tools/lookup")
def lookup():
    uid = request.get_data(as_text=True).strip()
    return jsonify([{"ID": eid, "Type": "Study", "Path": f"/studies/{eid}"}
                    for eid, e in ESTUDIOS.items() if e["StudyInstanceUID"] == uid]
                   + [{"ID": p, "Type": "Patient", "Path": f"/patients/{p}"} for p in
                      {pac_id(e["paciente"]["PatientID"]) for e in ESTUDIOS.values()
                       if e["paciente"]["PatientID"].upper() == uid.upper()}])


PACIENTE_TAGS = {"PatientName", "PatientID", "PatientBirthDate", "PatientSex"}


@app.get("/patients/<pacid>")
def paciente(pacid):
    ests = estudios_de(pacid)
    if not ests:
        abort(404)
    return jsonify({"ID": pacid, "Type": "Patient", "MainDicomTags": ESTUDIOS[ests[0]]["paciente"], "Studies": ests})


@app.post("/patients/<pacid>/modify")
def modificar_paciente(pacid):
    ests = estudios_de(pacid)
    if not ests:
        abort(404)
    rep = request.get_json().get("Replace", {})
    if "PatientID" not in rep:      # como Orthanc: a nivel paciente el PatientID es obligatorio
        return jsonify({"HttpStatus": 400, "Message": "Bad request", "Details": "When modifying a patient, her PatientID is required to be modified"}), 400
    for k in ests:
        _aplicar(k, rep)
    return jsonify({"ID": pac_id(rep["PatientID"]), "Type": "Patient"})


@app.delete("/patients/<pacid>")
def borrar_paciente(pacid):
    ests = estudios_de(pacid)
    if not ests:
        abort(404)
    for k in ests:
        ESTUDIOS.pop(k)
    return jsonify({})


def _aplicar(eid, rep):
    e = ESTUDIOS[eid]
    nuevo = eid
    if "PatientID" in rep and rep["PatientID"] != e["paciente"]["PatientID"]:
        nuevo = eid + "-mod"
    destino = dict(e, paciente=dict(e["paciente"]))
    for k, v in rep.items():
        (destino["paciente"] if k in PACIENTE_TAGS else destino)[k] = v
    ESTUDIOS[nuevo] = destino
    for sid in e["series_ids"]:
        SERIES[sid]["estudio"] = nuevo
        for iid in SERIES[sid]["instancias"]:
            INSTANCIAS[iid]["estudio"] = nuevo
    return nuevo


@app.post("/studies/<eid>/modify")
def modificar(eid):
    if eid not in ESTUDIOS:
        abort(404)
    rep = request.get_json().get("Replace", {})
    e = ESTUDIOS[eid]
    # como el Orthanc real: no deja cambiar datos del paciente en un solo estudio si el paciente tiene más
    if any(k in PACIENTE_TAGS for k in rep) and "PatientID" not in rep and len(estudios_de(pac_id(e["paciente"]["PatientID"]))) > 1:
        return jsonify({"HttpStatus": 400, "Message": "Bad request",
                        "Details": "Cannot modify patient tags of a study whose patient has other studies"}), 400
    nuevo = eid
    if "PatientID" in rep and rep["PatientID"] != e["paciente"]["PatientID"]:
        nuevo = eid + "-mod"
    destino = dict(e, paciente=dict(e["paciente"]))
    for k, v in rep.items():
        (destino["paciente"] if k in PACIENTE_TAGS else destino)[k] = v
    ESTUDIOS[nuevo] = destino
    for sid in e["series_ids"]:
        SERIES[sid]["estudio"] = nuevo
        for iid in SERIES[sid]["instancias"]:
            INSTANCIAS[iid]["estudio"] = nuevo
    return jsonify({"ID": nuevo, "Path": f"/studies/{nuevo}", "Type": "Study"})


@app.delete("/studies/<eid>")
def borrar_estudio(eid):
    if ESTUDIOS.pop(eid, None) is None:
        abort(404)
    return jsonify({})


@app.get("/studies/<eid>")
def study(eid):
    if eid not in ESTUDIOS:
        abort(404)
    return jsonify(estudio_json(eid))


@app.get("/studies/<eid>/series")
def study_series(eid):
    if eid not in ESTUDIOS:
        abort(404)
    return jsonify([{"ID": s, "MainDicomTags": {k: v for k, v in SERIES[s].items() if k[0].isupper()},
                     "Instances": SERIES[s]["instancias"]} for s in ESTUDIOS[eid]["series_ids"]])


@app.get("/series/<sid>/instances")
def series_instances(sid):
    if sid not in SERIES:
        abort(404)
    lista = [{"ID": i, "MainDicomTags": {"InstanceNumber": INSTANCIAS[i]["InstanceNumber"]}}
             for i in SERIES[sid]["instancias"]]
    return jsonify(list(reversed(lista)))  # desordenado a propósito


@app.get("/instances/<iid>/study")
def instance_study(iid):
    if iid not in INSTANCIAS:
        abort(404)
    return jsonify({"ID": INSTANCIAS[iid]["estudio"]})


@app.get("/series/<sid>/study")
def series_study(sid):
    if sid not in SERIES:
        abort(404)
    return jsonify({"ID": SERIES[sid]["estudio"]})


@app.delete("/instances/<iid>")
def borrar_instancia(iid):
    i = INSTANCIAS.pop(iid, None)
    if not i:
        abort(404)
    s = SERIES[i["serie"]]
    s["instancias"].remove(iid)
    if not s["instancias"]:          # como Orthanc: la serie vacía desaparece
        SERIES.pop(i["serie"]); ESTUDIOS[i["estudio"]]["series_ids"].remove(i["serie"])
    return jsonify({})


@app.delete("/series/<sid>")
def borrar_serie(sid):
    s = SERIES.pop(sid, None)
    if not s:
        abort(404)
    for iid in s["instancias"]:
        INSTANCIAS.pop(iid, None)
    ESTUDIOS[s["estudio"]]["series_ids"].remove(sid)
    return jsonify({})


@app.get("/instances/<iid>/preview")
def preview(iid):
    if iid not in INSTANCIAS:
        abort(404)
    inst = INSTANCIAS[iid]
    k, total = int(inst["InstanceNumber"]), inst["total"]
    im = Image.new("L", (512, 512), 0)
    dr = ImageDraw.Draw(im)
    if inst["mod"] == "CT":
        r = 200 * math.sin(math.pi * (k + 2) / (total + 4))
        dr.ellipse([256 - r, 256 - r * 1.15, 256 + r, 256 + r * 1.15], fill=235)
        dr.ellipse([256 - r + 14, 256 - r * 1.15 + 14, 256 + r - 14, 256 + r * 1.15 - 14], fill=95)
        dr.ellipse([226, 236, 246, 276], fill=40); dr.ellipse([266, 236, 286, 276], fill=40)
    elif inst["mod"] == "US":
        dr.pieslice([56, -200, 456, 500], 55, 125, fill=60)
        dr.ellipse([200 + k * 4, 220, 300 + k * 4, 300], fill=150)
    else:
        dr.rectangle([60, 40, 452, 480], fill=70)
        dr.ellipse([100, 100, 240, 420], fill=25); dr.ellipse([272, 100, 412, 420], fill=25)
        dr.ellipse([210, 250, 330, 400], fill=170)
    dr.text((10, 490), f"{inst['mod']} {k}/{total}", fill=255)
    buf = io.BytesIO()
    im.save(buf, "JPEG")
    return Response(buf.getvalue(), mimetype="image/jpeg")


@app.get("/studies/<eid>/archive")
def archive(eid):
    if eid not in ESTUDIOS:
        abort(404)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("LEEME.txt", "ZIP de prueba (Orthanc simulado)")
    return Response(buf.getvalue(), mimetype="application/zip")


@app.get("/studies/<eid>/media")
def media(eid):
    """Como Orthanc: ZIP con DICOMDIR e IMAGES/ (aquí archivos de prueba)."""
    if eid not in ESTUDIOS:
        abort(404)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("DICOMDIR", b"DICM-prueba")
        n = 0
        for sid in ESTUDIOS[eid]["series_ids"]:
            for _ in SERIES[sid]["instancias"]:
                z.writestr(f"IMAGES/IM{n}", b"DICM" + bytes(1000)); n += 1
    return Response(buf.getvalue(), mimetype="application/zip")


@app.get("/studies/<eid>/statistics")
def statistics(eid):
    if eid not in ESTUDIOS:
        abort(404)
    n = sum(len(SERIES[s]["instancias"]) for s in ESTUDIOS[eid]["series_ids"])
    return jsonify({"CountInstances": n, "DiskSizeMB": n * 0.5, "DiskSize": str(int(n * 0.5 * 1048576))})


@app.post("/dev/llega")
def dev_llega():
    """Solo pruebas: simula que un equipo envió un estudio con este número de acceso."""
    b = request.get_json()
    eid = b.get("id") or "est-" + b["AccessionNumber"].lower()   # id: varios estudios con el mismo número de acceso
    ESTUDIOS[eid] = dict(StudyInstanceUID=b.get("uid", "1.2.826.0.9." + str(len(ESTUDIOS))),
                         StudyDate=b.get("StudyDate") or hoy.strftime("%Y%m%d"),
                         StudyTime="101500", StudyDescription=b.get("StudyDescription", "TC TORAX"),
                         AccessionNumber=b["AccessionNumber"], InstitutionName="CENTRO NORTE", ReferringPhysicianName="",
                         paciente=dict(PatientName=b.get("PatientName", "PACIENTE^PRUEBA"), PatientID=b.get("PatientID", ""),
                                       PatientBirthDate=b.get("PatientBirthDate", ""), PatientSex="F"),
                         estable=b.get("estable", True),
                         series=[(b.get("Modality", "CT"), "Axial", 3)])
    e = ESTUDIOS[eid]; e["series_ids"] = []
    for n, (mod, desc, cant) in enumerate(e["series"], 1):
        sid = f"{eid}-s{n}"; e["series_ids"].append(sid)
        SERIES[sid] = dict(estudio=eid, Modality=mod, SeriesDescription=desc, SeriesNumber=str(n),
                           instancias=[f"{sid}-i{k}" for k in range(1, cant + 1)])
        for k, iid in enumerate(SERIES[sid]["instancias"], 1):
            INSTANCIAS[iid] = dict(serie=sid, estudio=eid, InstanceNumber=str(k), total=cant, mod=mod)
    return jsonify(ID=eid)


if __name__ == "__main__":
    app.run(port=8042)
