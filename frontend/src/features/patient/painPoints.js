export function clusterPainPoints(points, distance = 24) {
  const clusters = [];
  for (const point of points) {
    const connected = clusters.filter((cluster) =>
      cluster.some((member) => Math.hypot(point.x - member.x, point.y - member.y) <= distance));
    if (!connected.length) {
      clusters.push([point]);
      continue;
    }
    connected[0].push(point);
    for (const cluster of connected.slice(1)) {
      connected[0].push(...cluster);
      clusters.splice(clusters.indexOf(cluster), 1);
    }
  }
  return clusters.map((members) => ({
    id: members.map(({ id }) => id).sort().join('|'),
    x: members.reduce((total, point) => total + point.x, 0) / members.length,
    y: members.reduce((total, point) => total + point.y, 0) / members.length,
    members,
  }));
}
