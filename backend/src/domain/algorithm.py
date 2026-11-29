"""Map nested wind-tunnel flow modes through the pressure-neighborhood graph."""
import numpy as np
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import connected_components, laplacian
from scipy.sparse.linalg import ArpackNoConvergence, eigsh
from sklearn.cluster import KMeans
from sklearn.neighbors import NearestNeighbors
from sklearn.preprocessing import StandardScaler

from src.domain.numeric import matrix, number


CHANNELS = ("lead_cp", "trail_cp", "incidence_deg")
CHANNEL_WEIGHTS = (1.0, 1.0, 0.2)


def pressure_graph(data, width):
    neighbors = NearestNeighbors(n_neighbors=width).fit(data)
    distances, indexes = neighbors.kneighbors()
    local_scale = np.maximum(distances[:, -1], 1e-9)
    weights = np.exp(-(distances ** 2) / (local_scale[:, None] * local_scale[indexes]))
    directed = csr_matrix(
        (weights.ravel(), (np.repeat(np.arange(len(data)), width), indexes.ravel())),
        shape=(len(data), len(data)),
    )
    return directed.maximum(directed.T).tocsr()


def modes(graph):
    component_count, components = connected_components(graph)
    if component_count > 2:
        raise ValueError("The pressure graph is fragmented. Increase neighbors or sample missing incidence windows.")
    if component_count == 2:
        # The two connected components span the zero-eigenvalue subspace.
        return components, component_count, 0.0
    operator = laplacian(graph, normed=True).tocsr()
    initial = np.random.default_rng(107).normal(size=operator.shape[0])
    try:
        eigenvalues, embedding = eigsh(operator, k=2, which="SA", v0=initial, tol=1e-7)
    except ArpackNoConvergence as error:
        raise ValueError("The pressure graph embedding could not be resolved.") from error
    normalized = embedding / np.maximum(np.linalg.norm(embedding, axis=1, keepdims=True), 1e-12)
    spectral_modes = KMeans(n_clusters=2, n_init=10, random_state=33).fit_predict(normalized)
    return spectral_modes, component_count, max(0.0, float(np.sort(eigenvalues)[1]))


def evaluate(rows, params):
    readings = matrix(rows, CHANNELS)
    pressure = readings[:, :2]
    if len(np.unique(pressure, axis=0)) <= params.neighbors:
        raise ValueError("The sweep needs more distinct pressure pairs than graph neighbors.")
    transformed = StandardScaler().fit_transform(readings) * CHANNEL_WEIGHTS
    graph = pressure_graph(transformed, params.neighbors)
    labels, components, second_eigenvalue = modes(graph)
    if len(np.unique(labels)) != 2:
        raise ValueError("Two pressure modes could not be separated in the supplied sweep.")

    magnitude = np.linalg.norm(pressure, axis=1)
    inner = min((0, 1), key=lambda group: float(magnitude[labels == group].mean()))
    mode_names = np.where(labels == inner, "low-pressure-radius", "high-pressure-radius")
    degrees = np.asarray(graph.sum(axis=1)).ravel()
    edges = graph.tocoo()
    inside = labels[edges.row] == labels[edges.col]
    internal = np.bincount(edges.row[inside], weights=edges.data[inside], minlength=len(rows))
    purity = internal / np.maximum(degrees, 1e-12)
    catalog = []
    for group in (inner, 1 - inner):
        indexes = np.flatnonzero(labels == group)
        representative = indexes[np.argmax(internal[indexes])]
        catalog.append({
            "mode": str(mode_names[representative]),
            "sweep_points": len(indexes),
            "representative_sweep_id": rows[representative]["id"],
            "median_pressure_radius": number(np.median(magnitude[indexes])),
        })
    return {
        "metrics": {
            "graph_agreement": number(internal.sum() / degrees.sum()),
            "weighted_edge_count": graph.nnz // 2,
            "connected_components": components,
        },
        "diagnostics": {
            "mode_catalog": catalog,
            "second_laplacian_eigenvalue": number(second_eigenvalue),
            "incidence_channel_weight": CHANNEL_WEIGHTS[-1],
        },
        "records": [
            {"id": row["id"], "flow_mode": str(mode), "within_mode_neighbor_share": number(share),
             "pressure_radius": number(radius), "review": bool(share < 0.85)}
            for row, mode, share, radius in zip(rows, mode_names, purity, magnitude)
        ],
    }
