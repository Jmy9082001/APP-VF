
# -*- coding: utf-8 -*-
import sqlite3
import pandas as pd
import streamlit as st
import datetime as dt

st.set_page_config(page_title="Mi Hogar en Orden (Full)", page_icon="🧺", layout="centered")

DB_PATH = "mi_hogar_en_orden.db"
MOBILE_WIDTH = 420

# ---------------------- DB UTILS ----------------------
def init_db():
    with sqlite3.connect(DB_PATH) as con:
        cur = con.cursor()
        cur.execute("CREATE TABLE IF NOT EXISTS inventory (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, category TEXT, quantity REAL DEFAULT 0, unit TEXT, location TEXT, date_added TEXT, expiry_date TEXT, low_stock_threshold REAL DEFAULT 0, avg_duration_days INTEGER, notes TEXT)")
        cur.execute("CREATE TABLE IF NOT EXISTS purchases (id INTEGER PRIMARY KEY AUTOINCREMENT, date TEXT NOT NULL, store TEXT, total REAL, notes TEXT, created_at TEXT)")
        cur.execute("CREATE TABLE IF NOT EXISTS purchase_items (id INTEGER PRIMARY KEY AUTOINCREMENT, purchase_id INTEGER NOT NULL, item_name TEXT NOT NULL, category TEXT, quantity REAL, unit TEXT, unit_price REAL, subtotal REAL, FOREIGN KEY(purchase_id) REFERENCES purchases(id) ON DELETE CASCADE)")
        cur.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")
        cur.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('alert_days','7')")
        cur.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('monthly_budget','0')")
        con.commit()

def get_setting(key, default=None):
    with sqlite3.connect(DB_PATH) as con:
        cur = con.cursor()
        cur.execute("SELECT value FROM settings WHERE key=?", (key,))
        row = cur.fetchone()
        return row[0] if row else default

def set_setting(key, value):
    with sqlite3.connect(DB_PATH) as con:
        cur = con.cursor()
        cur.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))
        con.commit()

# ---------------------- DATA LAYERS ----------------------
def df_inventory():
    with sqlite3.connect(DB_PATH) as con:
        df = pd.read_sql_query("SELECT * FROM inventory", con)
    if not df.empty:
        today = pd.to_datetime(dt.date.today())
        df["date_added"] = pd.to_datetime(df["date_added"], errors="coerce")
        df["expiry_date"] = pd.to_datetime(df["expiry_date"], errors="coerce")
        df["dias_para_vencer"] = (df["expiry_date"] - today).dt.days
        df["fecha_agotamiento_est"] = pd.NaT
        mask = df["date_added"].notna() & df["avg_duration_days"].notna()
        df.loc[mask, "fecha_agotamiento_est"] = df.loc[mask, "date_added"] + pd.to_timedelta(df.loc[mask, "avg_duration_days"], unit="D")
        df["dias_para_agotar"] = (df["fecha_agotamiento_est"] - today).dt.days
        df["agotado"] = (df["quantity"].fillna(0) <= 0)
        df["semana_iso"] = df["date_added"].dt.strftime("%G-W%V")
    return df

def upsert_inventory(rec, rec_id=None):
    with sqlite3.connect(DB_PATH) as con:
        cur = con.cursor()
        if rec_id is None:
            cur.execute("INSERT INTO inventory(name,category,quantity,unit,location,date_added,expiry_date,low_stock_threshold,avg_duration_days,notes) VALUES(?,?,?,?,?,?,?,?,?,?)", rec)
            con.commit()
            return cur.lastrowid
        else:
            cur.execute("UPDATE inventory SET name=?, category=?, quantity=?, unit=?, location=?, date_added=?, expiry_date=?, low_stock_threshold=?, avg_duration_days=?, notes=? WHERE id=?", rec + (rec_id,))
            con.commit()
            return rec_id

def adjust_quantity(rec_id, delta):
    with sqlite3.connect(DB_PATH) as con:
        cur = con.cursor()
        cur.execute("UPDATE inventory SET quantity = COALESCE(quantity,0) + ? WHERE id=?", (delta, rec_id))
        con.commit()

def insert_purchase(date, store, items, notes):
    with sqlite3.connect(DB_PATH) as con:
        cur = con.cursor()
        total = sum((i.get("quantity") or 0) * (i.get("unit_price") or 0) for i in items)
        cur.execute("INSERT INTO purchases(date, store, total, notes, created_at) VALUES(?,?,?,?,?)", (date, store, total, notes, dt.datetime.now().isoformat()))
        pid = cur.lastrowid
        for i in items:
            qty = float(i.get("quantity") or 0)
            price = float(i.get("unit_price") or 0)
            cur.execute("INSERT INTO purchase_items(purchase_id,item_name,category,quantity,unit,unit_price,subtotal) VALUES(?,?,?,?,?,?,?)", (pid, i.get("item_name"), i.get("category"), qty, i.get("unit"), price, qty*price))
            # actualizar inventario
            if i.get("item_name"):
                cur.execute("SELECT id FROM inventory WHERE name=? AND IFNULL(unit,'')=IFNULL(?, '')", (i.get("item_name"), i.get("unit")))
                row = cur.fetchone()
                if row:
                    cur.execute("UPDATE inventory SET quantity = COALESCE(quantity,0) + ? WHERE id=?", (qty, row[0]))
                else:
                    cur.execute("INSERT INTO inventory(name,category,quantity,unit,location,date_added,low_stock_threshold,notes) VALUES(?,?,?,?,?,?,?,?)", (i.get("item_name"), i.get("category"), qty, i.get("unit"), "Despensa", dt.date.today().isoformat(), 0, "Añadido desde compra"))
        con.commit()
        return pid, total

def df_purchases():
    with sqlite3.connect(DB_PATH) as con:
        pur = pd.read_sql_query("SELECT * FROM purchases ORDER BY date DESC, id DESC", con)
        items = pd.read_sql_query("SELECT * FROM purchase_items", con)
    return pur, items

def df_avg_prices():
    with sqlite3.connect(DB_PATH) as con:
        items = pd.read_sql_query("SELECT item_name, unit, unit_price FROM purchase_items", con)
    if items.empty:
        return pd.DataFrame(columns=["item_name","avg_price","unit"])
    g = items.groupby(["item_name","unit"])["unit_price"].mean().reset_index()
    g.rename(columns={"unit_price":"avg_price"}, inplace=True)
    return g

# ---------------------- CSV IMPORT ----------------------
REQUIRED_COLS = ["date","store","item_name","category","quantity","unit","unit_price","notes"]

def import_csv(df):
    df = df.copy()
    df.columns = [c.strip().lower() for c in df.columns]
    missing = [c for c in REQUIRED_COLS if c not in df.columns]
    if missing:
        raise ValueError("Faltan columnas: " + ", ".join(missing))
    df["date"] = pd.to_datetime(df["date"], errors="coerce").dt.date
    df["quantity"] = pd.to_numeric(df["quantity"], errors="coerce").fillna(0).astype(float)
    df["unit_price"] = pd.to_numeric(df["unit_price"], errors="coerce").fillna(0).astype(float)
    df["notes"] = df["notes"].fillna("")
    inserted = 0
    total_sum = 0.0
    for (d, s, n), sub in df.groupby(["date","store","notes"]):
        items = []
        for _, r in sub.iterrows():
            items.append({"item_name": r["item_name"], "category": r["category"], "quantity": float(r["quantity"]), "unit": r["unit"], "unit_price": float(r["unit_price"])})
        pid, tot = insert_purchase(d.isoformat(), s, items, n)
        inserted += 1
        total_sum += tot
    # aplicar avg_duration_days si viene
    if "avg_duration_days" in df.columns:
        m = df.groupby("item_name")["avg_duration_days"].mean().round().astype(int)
        with sqlite3.connect(DB_PATH) as con:
            cur = con.cursor()
            for name, avg_d in m.items():
                cur.execute("SELECT id FROM inventory WHERE name=?", (name,))
                row = cur.fetchone()
                if row:
                    cur.execute("UPDATE inventory SET avg_duration_days=? WHERE id=?", (int(avg_d), row[0]))
                else:
                    cur.execute("INSERT INTO inventory(name, category, quantity, unit, location, date_added, low_stock_threshold, avg_duration_days, notes) VALUES(?,?,?,?,?,?,?,?,?)", (name, None, 0, None, 'Despensa', dt.date.today().isoformat(), 0, int(avg_d), 'Importado CSV (solo tiempo de uso)'))
            con.commit()
    return inserted, total_sum

# ---------------------- UI HELPERS ----------------------
def header():
    st.markdown(
        "<div style='max-width:{}px;margin:0 auto;text-align:center'>"
        "<h2 style='margin-bottom:4px'>🧺 Mi Hogar en Orden</h2>"
        "<div style='color:#6b7280'>Mobile+ • Completa</div>"
        "</div>".format(MOBILE_WIDTH),
        unsafe_allow_html=True
    )

def product_card(row, alert_days):
    color = "#10b981"; info = "OK"
    if pd.notna(row.get("dias_para_vencer")) and row["dias_para_vencer"] is not None and row["dias_para_vencer"] <= alert_days:
        color = "#f59e0b"; info = "Vence en {} d".format(int(row["dias_para_vencer"]))
    if (row.get("quantity") or 0) <= (row.get("low_stock_threshold") or 0):
        color = "#ef4444"; info = "Bajo stock"
    if pd.notna(row.get("dias_para_agotar")) and row["dias_para_agotar"] is not None and row["dias_para_agotar"] <= alert_days:
        color = "#ef4444"; info = "Se agota en {} d".format(int(row["dias_para_agotar"]))
    status = "Agotado" if (row.get("quantity") or 0) <= 0 else "Disponible"
    html = (
        "<div style=\"max-width:%spx;border:1px solid #eee;border-radius:16px;padding:12px;margin:8px 0;box-shadow:0 2px 8px rgba(0,0,0,0.05)\">"
        "  <div style=\"display:flex;justify-content:space-between;align-items:center\">"
        "    <div>"
        "      <div style=\"font-weight:600;font-size:16px\">%s <span style=\"font-weight:400;color:#6b7280\">(%s)</span></div>"
        "      <div style=\"color:#6b7280;font-size:13px\">%s - %s</div>"
        "    </div>"
        "    <div style=\"font-size:18px;font-weight:700\">%s</div>"
        "  </div>"
        "  <div style=\"margin-top:6px; display:flex; gap:8px; flex-wrap:wrap\">"
        "    <span style=\"background:%s;color:white;padding:3px 8px;border-radius:999px;font-size:12px\">%s</span>"
        "    <span style=\"background:%s;color:white;padding:3px 8px;border-radius:999px;font-size:12px\">%s</span>"
        "  </div>"
        "</div>"
    ) % (
        MOBILE_WIDTH, row["name"], (row.get("unit") or "u"), (row.get("category") or "-"), (row.get("location") or "-"), "{:g}".format(row.get("quantity", 0)),
        color, info, ("#6b7280" if status == "Disponible" else "#111827"), status
    )
    st.markdown(html, unsafe_allow_html=True)

# ---------------------- APP ----------------------
init_db()
header()

tab = st.segmented_control("Navegación", ["Inicio","Compras","Inventario","Alertas","Lista","Config"], default="Inicio")
alert_days = int(get_setting("alert_days", 7) or 7)

# ---------------------- INICIO ----------------------
if tab == "Inicio":
    inv = df_inventory()
    pur, items = df_purchases()
    c1, c2, c3, c4 = st.columns(4)
    with c1:
        st.metric("Productos únicos", 0 if inv.empty else inv["name"].nunique())
    with c2:
        st.metric("Unidades totales", 0 if inv.empty else int(inv["quantity"].sum()))
    with c3:
        st.metric("Nº de compras", 0 if pur.empty else len(pur))
    with c4:
        if pur.empty:
            st.metric("Gasto del mes", "$0.00")
        else:
            pur["date"] = pd.to_datetime(pur["date"], errors="coerce")
            this_month = dt.date.today().strftime("%Y-%m")
            gasto_mes = float(pur[pur["date"].dt.to_period("M").astype(str) == this_month]["total"].sum())
            st.metric("Gasto del mes", "${:,.2f}".format(gasto_mes))
    st.subheader("Productos comunes y poco comunes")
    if 'items' in locals() and not items.empty:
        freq = items.groupby("item_name")["quantity"].count().sort_values(ascending=False)
        comunes = freq.head(5)
        raros = freq.tail(5) if len(freq) >= 5 else freq.tail(len(freq))
        colA, colB = st.columns(2)
        with colA:
            st.write("Más comunes:")
            for n, v in comunes.items():
                st.write("- {} ({} compras)".format(n, int(v)))
        with colB:
            st.write("Menos comunes:")
            for n, v in raros.items():
                st.write("- {} ({} compras)".format(n, int(v)))
    else:
        st.caption("Carga compras o CSV para ver estadísticas.")

# ---------------------- COMPRAS ----------------------
elif tab == "Compras":
    st.subheader("Registrar compra (modo rápido)")
    with st.form("quick_buy"):
        seg = st.radio("Segmentación", ["Semana","Mes"], horizontal=True)
        fecha = st.date_input("Fecha", value=dt.date.today())
        if seg == "Semana":
            wk = fecha.isocalendar().week
            st.caption("Semana {} del {}".format(wk, fecha.year))
        tienda = st.text_input("Tienda/Proveedor", value="")
        st.write("Productos comprados")
        items_df = st.data_editor(
            pd.DataFrame([{"item_name":"Leche","category":"Alimentos","quantity":1.0,"unit":"u","unit_price":1.2}]),
            num_rows="dynamic",
            column_config={
                "item_name":"Producto",
                "category": st.column_config.SelectboxColumn("Categoría", options=["Alimentos","Limpieza","Higiene","Medicamentos","Otros"]),
                "quantity": st.column_config.NumberColumn("Cantidad", step=1.0, min_value=0.0),
                "unit": "Unidad",
                "unit_price": st.column_config.NumberColumn("Precio Unitario", step=0.01, min_value=0.0)
            }
        )
        notas = st.text_input("Notas", value="")
        ok = st.form_submit_button("Guardar compra", use_container_width=True)
    if ok:
        pid, total = insert_purchase(fecha.isoformat(), tienda, items_df.to_dict("records"), notas)
        st.success("Compra #{} registrada. Total: ${:,.2f}".format(pid, total))

    st.divider()
    st.subheader("📥 Importar compras desde CSV")
    st.caption("Columnas: date, store, item_name, category, quantity, unit, unit_price, notes, (opcional) avg_duration_days")
    up = st.file_uploader("Selecciona un CSV", type=["csv"])
    if up is not None:
        try:
            df = pd.read_csv(up)
            st.write("Vista previa:", df.head(8))
            if st.button("Importar CSV", use_container_width=True):
                c, tot = import_csv(df)
                st.success("Importadas {} compras. Total acumulado ${:,.2f}".format(c, tot))
        except Exception as e:
            st.error("Error al leer/importar: {}".format(e))

    st.divider()
    st.subheader("Histórico por periodo")
    fmodo = st.radio("Ver por", ["Semana","Mes"], horizontal=True, key="hist")
    pur, items = df_purchases()
    if pur.empty:
        st.info("No hay compras todavía.")
    else:
        pur["date"] = pd.to_datetime(pur["date"], errors="coerce")
        if fmodo == "Mes":
            pur["Periodo"] = pur["date"].dt.to_period("M").astype(str)
        else:
            pur["Periodo"] = pur["date"].dt.strftime("%G-W%V")
        per = st.selectbox("Selecciona periodo", sorted(pur["Periodo"].unique(), reverse=True))
        sub = pur[pur["Periodo"] == per]
        st.metric("Compras", len(sub))
        st.metric("Gasto", "${:,.2f}".format(sub["total"].sum()))
        if not items.empty:
            try:
                items["purchase_id"] = items["purchase_id"].astype(int)
                ids = set(sub["id"].astype(int).tolist())
                subset = items[items["purchase_id"].isin(ids)]
                top = subset.groupby("item_name")["quantity"].sum().sort_values(ascending=False).head(6)
                st.write("Top productos del periodo:")
                for name, qty in top.items():
                    st.write("- {}: {:g}".format(name, qty))
            except Exception:
                pass

# ---------------------- INVENTARIO ----------------------
elif tab == "Inventario":
    st.subheader("Inventario (tarjetas) + filtros")
    inv = df_inventory()
    if inv.empty:
        st.info("No hay productos aún. Registra una compra o importa CSV.")
    else:
        colf1, colf2, colf3 = st.columns(3)
        with colf1:
            fcat = st.selectbox("Categoría", ["Todas"] + sorted([c for c in inv["category"].dropna().unique().tolist()]))
        with colf2:
            q = st.text_input("Buscar")
        with colf3:
            fweek = st.selectbox("Semana ISO", ["Todas"] + sorted(inv["semana_iso"].dropna().unique().tolist(), reverse=True))
        df = inv.copy()
        if fcat != "Todas":
            df = df[df["category"] == fcat]
        if q:
            ql = q.lower()
            df = df[df["name"].str.lower().str.contains(ql)]
        if fweek != "Todas":
            df = df[df["semana_iso"] == fweek]
        for _, r in df.sort_values("name").iterrows():
            product_card(r, alert_days)

        st.divider()
        st.subheader("Agregar / Editar")
        with st.form("add_edit", clear_on_submit=True):
            edit_mode = st.checkbox("Editar existente (por ID)", value=False)
            rec_id = st.number_input("ID (solo si editas)", min_value=1, step=1, value=1) if edit_mode else None
            name = st.text_input("Producto *")
            category = st.selectbox("Categoría", ["Alimentos","Limpieza","Higiene","Medicamentos","Otros"])
            qty = st.number_input("Cantidad", min_value=0.0, step=1.0, value=1.0)
            unit = st.text_input("Unidad", value="u")
            location = st.text_input("Ubicación", value="Despensa")
            date_added = st.date_input("Fecha ingreso", value=dt.date.today())
            expiry_date = st.date_input("Vence (opcional)", value=None, format="YYYY-MM-DD")
            low_thr = st.number_input("Umbral bajo stock", min_value=0.0, step=1.0, value=0.0)
            avg_days = st.number_input("Tiempo de uso (días)", min_value=0, step=1, value=0)
            notes = st.text_area("Notas")
            ok2 = st.form_submit_button("Guardar")
        if ok2:
            exp_str = expiry_date.isoformat() if isinstance(expiry_date, dt.date) else None
            rec = (name, category, qty, unit, location, date_added.isoformat(), exp_str, low_thr, (avg_days or None), notes)
            rid = upsert_inventory(rec, rec_id=int(rec_id) if edit_mode else None)
            st.success("Producto guardado (ID {}).".format(rid))

        st.subheader("Ajuste rápido")
        colq1, colq2, colq3 = st.columns(3)
        with colq1:
            sel_id = st.number_input("ID", min_value=1, step=1, value=1)
        with colq2:
            delta = st.number_input("Ajuste (+/-)", step=1.0, value=0.0)
        with colq3:
            if st.button("Aplicar"):
                adjust_quantity(int(sel_id), float(delta))
                st.success("Cantidad actualizada.")

# ---------------------- ALERTAS ----------------------
elif tab == "Alertas":
    st.subheader("Alertas inteligentes")
    inv = df_inventory()
    if inv.empty:
        st.info("Sin datos de inventario.")
    else:
        low_stock = inv[(inv["quantity"] <= inv["low_stock_threshold"].fillna(-1))]
        expiring = inv[(inv["expiry_date"].notna()) & (inv["dias_para_vencer"] <= alert_days)]
        runout = inv[(inv["fecha_agotamiento_est"].notna()) & (inv["dias_para_agotar"] <= alert_days)]

        st.markdown("### Bajo stock")
        if low_stock.empty:
            st.caption("Sin alertas")
        else:
            for _, r in low_stock.iterrows():
                product_card(r, alert_days)

        st.markdown("### Próximos a vencer")
        if expiring.empty:
            st.caption("Sin alertas")
        else:
            for _, r in expiring.iterrows():
                product_card(r, alert_days)

        st.markdown("### Por agotarse (estimado)")
        if runout.empty:
            st.caption("Sin alertas")
        else:
            for _, r in runout.iterrows():
                product_card(r, alert_days)

# ---------------------- LISTA ----------------------
elif tab == "Lista":
    st.subheader("Lista de compras sugerida con costo estimado")
    pur, items = df_purchases()
    avg = df_avg_prices()
    if items.empty:
        st.info("Aún no hay historial suficiente. Registra o importa compras para sugerencias.")
    else:
        freq = items.groupby("item_name")["quantity"].count().sort_values(ascending=False).head(15)
        sugeridos = list(freq.index)
        st.caption("Selecciona productos y define cantidad para ver el costo estimado según precio promedio histórico.")
        seleccion = {}
        cantidades = {}
        for name in sugeridos:
            col1, col2 = st.columns([3,1])
            with col1:
                seleccion[name] = st.checkbox(name, value=True)
            with col2:
                cantidades[name] = st.number_input("Cant.", min_value=1.0, step=1.0, value=1.0, key=f"qty_{name}")
        seleccionados = [n for n, v in seleccion.items() if v]

        if seleccionados:
            st.divider()
            st.subheader("Resumen de costo estimado")
            merged = avg[avg["item_name"].isin(seleccionados)].copy()
            if merged.empty:
                st.caption("No hay precios históricos suficientes para los seleccionados.")
            else:
                merged["cantidad"] = merged["item_name"].map(cantidades).astype(float)
                merged["subtotal_est"] = merged["avg_price"] * merged["cantidad"]
                total = float(merged["subtotal_est"].sum())
                st.write("Detalle:")
                for _, r in merged.iterrows():
                    st.write("- {} ({}): {} x ${:.2f} = ${:.2f}".format(r["item_name"], r["unit"], r["cantidad"], r["avg_price"], r["subtotal_est"]))
                st.success("Total estimado: ${:,.2f}".format(total))
        else:
            st.caption("Selecciona al menos un producto.")

# ---------------------- CONFIG ----------------------
elif tab == "Config":
    st.subheader("Parámetros")
    a = st.number_input("Días de anticipación para alertas", min_value=1, step=1, value=int(get_setting("alert_days", 7) or 7))
    b = st.number_input("Presupuesto mensual ($)", min_value=0.0, step=10.0, value=float(get_setting("monthly_budget", 0) or 0))
    if st.button("Guardar ajustes", use_container_width=True):
        set_setting("alert_days", int(a))
        set_setting("monthly_budget", float(b))
        st.success("Ajustes guardados.")

st.caption("Mi Hogar en Orden • Full App • Compatible con DB del MVP + CSV con avg_duration_days")
