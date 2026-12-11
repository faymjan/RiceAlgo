import argparse
import os
import sys

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from vector_extraction import process_sr_and_extract_vector


def main() -> None:
    parser = argparse.ArgumentParser(description='Smoke test for SR + boundary extraction pipeline.')
    parser.add_argument('--input', required=True, help='Input TIFF path')
    parser.add_argument('--outputs', required=True, help='Output directory')
    parser.add_argument('--scale', type=int, default=2, help='SR scale factor')
    parser.add_argument('--preset', default='standard', choices=['conservative', 'standard', 'aggressive'])
    parser.add_argument('--opening', type=int, default=3)
    parser.add_argument('--min-area-ratio', type=float, default=0.01)
    parser.add_argument('--max-area-ratio', type=float, default=0.30)
    parser.add_argument('--compactness-min', type=float, default=0.12)
    parser.add_argument('--elongation-max', type=float, default=8.0)
    parser.add_argument('--rectangularity-min', type=float, default=0.30)
    parser.add_argument('--edge-texture-factor', type=float, default=0.65)
    args = parser.parse_args()

    os.makedirs(args.output, exist_ok=True)
    result = process_sr_and_extract_vector(
        input_tif=args.input,
        output_dir=args.output,
        scale_factor=args.scale,
        regularization_preset=args.preset,
        opening_iterations=args.opening,
        min_area_ratio=args.min_area_ratio,
        max_area_ratio=args.max_area_ratio,
        compactness_min=args.compactness_min,
        elongation_max=args.elongation_max,
        rectangularity_min=args.rectangularity_min,
        edge_texture_factor=args.edge_texture_factor,
    )
    print('Done.')
    print(f"fields={result.get('field_count')}")
    print(f"sam_enabled={result.get('sam_enabled')}")
    print(f"sam_message={result.get('sam_message')}")
    print(f"diagnostic_geojson={result.get('diagnostic_geojson_path')}")
    print(f"diagnostic_reason_counts={result.get('diagnostic_reason_counts')}")
    print(f"geojson={result.get('boundary_geojson_path')}")


if __name__ == '__main__':
    main()

