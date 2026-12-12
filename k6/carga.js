// Prueba de carga con k6: simula clientes de la banca por Internet entrando por el Ingress.
// Perfiles: PERFIL=corta (~2,5 min, hasta 80 usuarios) | PERFIL=completa (~6 min, hasta 120 usuarios)
import http from 'k6/http';
import { check, sleep } from 'k6';

const BASE = __ENV.BASE || 'http://ingress-nginx-controller.ingress-nginx.svc.cluster.local';
const PERFILES = {
  corta:    [{ duration: '20s', target: 30 }, { duration: '30s', target: 80 }, { duration: '75s', target: 80 }, { duration: '20s', target: 0 }],
  completa: [{ duration: '30s', target: 40 }, { duration: '60s', target: 80 }, { duration: '120s', target: 120 }, { duration: '90s', target: 120 }, { duration: '30s', target: 0 }],
};

export const options = {
  stages: PERFILES[__ENV.PERFIL || 'corta'],
  thresholds: { http_req_failed: ['rate<0.05'], http_req_duration: ['p(95)<1500'] },
  summaryTrendStats: ['avg', 'med', 'p(95)', 'max'],
};

const cuenta = (cliente, n) => `191000${String(cliente).padStart(4, '0')}${n}`;
const azar = (min, max) => Math.floor(Math.random() * (max - min + 1)) + min;
const JSON_HDR = { headers: { 'Content-Type': 'application/json' } };

export default function () {
  const cliente = azar(1, 40);
  const r1 = http.get(`${BASE}/api/cuentas/clientes/${cliente}/cuentas`, { tags: { op: 'consultar_cuentas' } });
  check(r1, { 'cuentas 200': (r) => r.status === 200 });

  if (Math.random() < 0.6) {
    let destino = azar(1, 40);
    if (destino === cliente) destino = (destino % 40) + 1;
    const cuerpo = JSON.stringify({ origen: cuenta(cliente, azar(1, 2)), destino: cuenta(destino, azar(1, 2)),
                                    monto: (Math.random() * 145 + 5).toFixed(2), descripcion: 'Prueba de carga k6' });
    const r2 = http.post(`${BASE}/api/transferencias/transferencias`, cuerpo, { ...JSON_HDR, tags: { op: 'transferir' } });
    check(r2, { 'transferencia 201': (r) => r.status === 201 });
  }
  if (Math.random() < 0.3) {
    const r3 = http.get(`${BASE}/api/cuentas/cuentas/${cuenta(cliente, 1)}/movimientos?limite=10`, { tags: { op: 'movimientos' } });
    check(r3, { 'movimientos 200': (r) => r.status === 200 });
  }
  sleep(Math.random() * 0.5 + 0.3);
}
