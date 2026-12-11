// admin-user-access — "Acceso de clientes" del panel admin (beepex-admin.html).
//
// Solo para admins (profiles.is_admin): el panel la llama con el token del admin logueado.
//   POST { action: "list" }                     → usuarios con email, último ingreso y WhatsApp
//   POST { action: "recovery_link", user_id }  → link para que el cliente elija una contraseña nueva
//
// El link apunta DIRECTO al catálogo con ?token_hash=...&type=recovery (no a /auth/v1/verify): así la
// vista previa que arma WhatsApp al pegar el link no puede "usar" el token, porque solo baja el HTML;
// el token se canjea recién cuando el cliente abre la página (initAuth en beepex-cuyo.html).
// generateLink NO manda mail. Como cualquier pedido de recuperación, anula los links anteriores del
// usuario y vale lo mismo que el del mail (1 hora, MAILER_OTP_EXP del proyecto).
// Cada link generado queda en public.admin_acciones (migración 0011).
//
// Desplegada con verify_jwt = true: el gateway ya rechaza pedidos sin un JWT válido.

import { createClient } from "https://esm.sh/@supabase/supabase-js@2";

const SUPABASE_URL = Deno.env.get("SUPABASE_URL") ?? "https://mmerrzniuxbrjryhcsda.supabase.co";
const SERVICE_ROLE_KEY = Deno.env.get("SERVICE_ROLE_KEY") ?? Deno.env.get("SUPABASE_SERVICE_ROLE_KEY") ?? "";
const CATALOG_URL = Deno.env.get("CATALOG_URL") ?? "https://fmz-mza.github.io/Beepexcuyo/beepex-cuyo.html";
const LINK_TTL_MIN = 60;

const CORS = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Headers": "authorization, apikey, content-type, x-client-info",
  "Access-Control-Allow-Methods": "POST, OPTIONS",
};

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { ...CORS, "Content-Type": "application/json" },
  });
}

Deno.serve(async (req) => {
  if (req.method === "OPTIONS") return new Response("ok", { headers: CORS });
  if (req.method !== "POST") return json({ error: "Método no permitido" }, 405);
  if (!SERVICE_ROLE_KEY) return json({ error: "SERVICE_ROLE_KEY no configurada" }, 500);

  const admin = createClient(SUPABASE_URL, SERVICE_ROLE_KEY, {
    auth: { persistSession: false, autoRefreshToken: false },
  });

  // ── Quién llama: tiene que ser un admin ─────────────────────────────────────
  const jwt = (req.headers.get("Authorization") ?? "").replace(/^Bearer\s+/i, "");
  if (!jwt) return json({ error: "Falta iniciar sesión" }, 401);
  const { data: caller, error: callerErr } = await admin.auth.getUser(jwt);
  if (callerErr || !caller?.user) return json({ error: "Sesión vencida, volvé a ingresar" }, 401);
  const { data: callerProfile } = await admin
    .from("profiles").select("is_admin").eq("id", caller.user.id).maybeSingle();
  if (!callerProfile?.is_admin) return json({ error: "Solo administradores" }, 403);

  let body: { action?: string; user_id?: string } = {};
  try { body = await req.json(); } catch { /* sin body */ }

  try {
    // ── Lista de usuarios con email ───────────────────────────────────────────
    if (body.action === "list") {
      const users: { id: string; email: string; last_sign_in_at: string | null; created_at: string }[] = [];
      for (let page = 1; ; page++) {
        const { data, error } = await admin.auth.admin.listUsers({ page, perPage: 1000 });
        if (error) throw error;
        for (const u of data.users) {
          users.push({
            id: u.id,
            email: u.email ?? "",
            last_sign_in_at: u.last_sign_in_at ?? null,
            created_at: u.created_at,
          });
        }
        if (data.users.length < 1000) break;
      }
      const { data: clients } = await admin
        .from("clients").select("profile_id, telefono_wa, telefono").not("profile_id", "is", null);
      const phone: Record<string, string> = {};
      for (const c of clients ?? []) {
        const p = String(c.telefono_wa || c.telefono || "").replace(/\D/g, "");
        if (p && c.profile_id && !phone[c.profile_id]) phone[c.profile_id] = p;
      }
      return json({ users: users.map((u) => ({ ...u, whatsapp: phone[u.id] ?? null })) });
    }

    // ── Link de recuperación para mandar por WhatsApp ─────────────────────────
    if (body.action === "recovery_link") {
      const userId = String(body.user_id ?? "");
      if (!/^[0-9a-f-]{36}$/i.test(userId)) return json({ error: "Usuario inválido" }, 400);
      const { data: target, error: tErr } = await admin.auth.admin.getUserById(userId);
      if (tErr || !target?.user?.email) return json({ error: "No se encontró el usuario" }, 404);
      const email = target.user.email;

      const { data: link, error: lErr } = await admin.auth.admin.generateLink({
        type: "recovery",
        email,
        options: { redirectTo: CATALOG_URL },
      });
      if (lErr || !link?.properties?.hashed_token) throw lErr ?? new Error("No se pudo generar el link");

      const url = `${CATALOG_URL}?token_hash=${encodeURIComponent(link.properties.hashed_token)}&type=recovery`;
      const expiresAt = new Date(Date.now() + LINK_TTL_MIN * 60 * 1000).toISOString();

      await admin.from("admin_acciones").insert({
        admin_id: caller.user.id,
        accion: "recovery_link",
        user_id: userId,
        detalle: { email, expires_at: expiresAt },
      });

      return json({ url, email, expires_at: expiresAt });
    }

    return json({ error: "Acción desconocida" }, 400);
  } catch (e) {
    console.error("admin-user-access", body.action, e);
    return json({ error: (e as Error)?.message ?? "Error interno" }, 500);
  }
});
