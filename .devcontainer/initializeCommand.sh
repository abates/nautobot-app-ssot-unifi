#!/bin/sh

input_file="development/development.env"
output_file="development/.env"

# Ensure the output file is empty/created before starting
: > "$output_file"

while IFS= read -r line || [ -n "$line" ]; do
    case "$line" in
        "USER_"*)
            # Skip lines starting with the prefix
            continue
            ;;
        *)
            # Write all other lines to the output file
            printf '%s\n' "$line" >> "$output_file"
            ;;
    esac
done < "$input_file"
printf 'USER_USERNAME=%s\n' ${USER} >> "$output_file"
printf 'USER_UID=%s\n' $(id -u) >> "$output_file"
printf 'USER_GID=%s\n' $(id -g) >> "$output_file"
