function iqview_stdin(data, fs, fc, type)
%IQVIEW_STDIN  Open IQView Spectrogram Viewer with data piped directly from
%              MATLAB's workspace - no intermediate file written to disk.
%
%   Usage:
%       iqview_stdin(data, fs)
%       iqview_stdin(data, fs, fc)
%       iqview_stdin(data, fs, fc, 'complex64')
%
%   Parameters:
%       data  - Complex vector of IQ samples (converted to float32 internally)
%       fs    - Sample rate in Hz  (e.g. 2e6 for 2 MHz)
%       fc    - Center frequency in Hz (default: 0)
%       type  - IQ data type string passed to IQView (default: 'complex64')
%
%   Example:
%       fs   = 2e6;
% t = (0 : fs * 0.5 - 1)' / fs;
% data = 0.8 * exp(2j * pi * 250e3 * t) + 0.4 * exp(2j * pi * -150e3 * t);
% iqview_stdin(data, fs);
%
% Requirements:
% -Python 3.x with IQView installed(or run from the project root)
% -MATLAB R2009b + (uses Java ProcessBuilder, no toolbox required)

if nargin < 3 || isempty(fc)
    fc = 0;
end
if nargin < 4 || isempty(type)
    type = 'complex64';
end

% Normalize type name and serialize bytes to match IQView's exact wire format
type_str = lower(strtrim(char(type)));
if strncmp(type_str, 'np.', 3)
    type_str = type_str(4:end);
end

data_vec = data(:);
n_samples = numel(data_vec);
switch type_str
    case 'complex64'
        % Interleaved float32: [ r0, i0, r1, i1, ... ]
        d = single(data_vec);
        interleaved = zeros(2 * n_samples, 1, 'single');
        interleaved(1 : 2 : end) = real(d);
        interleaved(2 : 2 : end) = imag(d);
        byte_data = typecast(interleaved, 'uint8');
    case 'complex128'
        % Interleaved float64: [ r0, i0, r1, i1, ... ]
        d = double(data_vec);
        interleaved = zeros(2 * n_samples, 1, 'double');
        interleaved(1 : 2 : end) = real(d);
        interleaved(2 : 2 : end) = imag(d);
        byte_data = typecast(interleaved, 'uint8');
    case 'int16'
        % Interleaved int16 IQ: [ r0, i0, r1, i1, ... ]
        interleaved = zeros(2 * n_samples, 1, 'int16');
        interleaved(1 : 2 : end) = int16(real(data_vec));
        interleaved(2 : 2 : end) = int16(imag(data_vec));
        byte_data = typecast(interleaved, 'uint8');
    case 'float32'
        % Real float32 samples
        byte_data = typecast(single(real(data_vec)), 'uint8');
    case 'float64'
        % Real float64 samples
        byte_data = typecast(double(real(data_vec)), 'uint8');
    otherwise
        error('iqview_stdin:UnsupportedType', ...
            'Unsupported type "%s". Valid types: complex64, complex128, int16, float32, float64.', type_str);
end
total_bytes = numel(byte_data);
% Build argument list and launch IQView via Java ProcessBuilder
% (ProcessBuilder is used because MATLAB's system() can't write to a subprocess's stdin)
cmd_args = {'iqview', '--stdin', sprintf('--rate=%.15g', fs), sprintf('--fc=%.15g', fc), '-t', type_str};
pb = java.lang.ProcessBuilder(cmd_args);
% Redirect child stdout/stderr to the OS null sink instead of an unread pipe
% to prevent deadlocking MATLAB/IQView once the OS pipe buffer fills.
if ispc
    null_sink = java.io.File('NUL');
else
    null_sink = java.io.File('/dev/null');
end
pb.redirectOutput(null_sink);
pb.redirectError(null_sink);

fprintf('Launching IQView and streaming %d samples as %s (%.2f MB)...\n', n_samples, type_str, total_bytes / 1024^2);
proc = pb.start();
stdin_stream = proc.getOutputStream();

chunk_size = 64 * 1024 * 1024;
total_bytes = numel(byte_data);
for i = 1:chunk_size:total_bytes
    end_idx = min(i + chunk_size - 1, total_bytes);
    current_chunk = byte_data(i:end_idx);
    stdin_stream.write(current_chunk); 
end

stdin_stream.flush();
stdin_stream.close();
% EOF - signals Python's sys.stdin.buffer.read() to return

fprintf('Data sent (%.2f MB). IQView is loading...\n', total_bytes / 1024^2);
% IQView runs independently; we do not wait for it to exit.
end
