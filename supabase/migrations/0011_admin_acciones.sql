-- Registro de acciones sensibles hechas desde el panel admin (por ahora: links de recuperación de
-- contraseña generados para mandar por WhatsApp, edge function admin-user-access).
-- Solo la edge function (service role) escribe; los admins pueden leer.
create table if not exists public.admin_acciones (
  id bigint generated always as identity primary key,
  admin_id uuid references auth.users(id) on delete set null,
  accion text not null,
  user_id uuid references auth.users(id) on delete set null,
  detalle jsonb,
  created_at timestamptz not null default now()
);

create index if not exists admin_acciones_user_idx on public.admin_acciones (user_id, created_at desc);

alter table public.admin_acciones enable row level security;

drop policy if exists "Admin ve acciones" on public.admin_acciones;
create policy "Admin ve acciones" on public.admin_acciones
  for select to authenticated using (is_admin());

revoke insert, update, delete on public.admin_acciones from anon, authenticated;
